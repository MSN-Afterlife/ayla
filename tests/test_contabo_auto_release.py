"""Isolated regression tests for Contabo automatic and manual release dispatch."""
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
HOST = REPO / "deploy" / "contabo-release"
SHA = "a" * 40
OLD = "b" * 40


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash"), "Linux with bash required")
class ContaboAutoReleaseTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.env = {**os.environ, "FAKE_STATE": str(self.state), "FAKE_HEAD": SHA}
        fake_git = self._stub("git", """if [[ $FAKE_GIT_UNREACHABLE == 1 ]]; then exit 1; fi
printf '%s\\trefs/heads/main\\n' "$FAKE_HEAD"
""")
        fake_systemctl = self._stub("systemctl", """if [[ $1 == show ]]; then echo inactive; else printf '%s\\n' "$*" >> "$FAKE_STATE/calls"; fi
""")
        self.production_lock = self.root / "prod.lock"
        self.production_lock.touch()
        fake_readlink = self._stub("readlink", f'if [[ $2 == "{self.production_lock}" ]]; then printf "%s\\n" "$2"; else printf "%s\\n" "/opt/ayla/prod/releases/{OLD}"; fi\n')
        fake_docker = self._stub("docker", "printf '%s\\n' unhealthy\n")
        fake_sudo = self._stub("sudo", "printf '%s\\n' \"$*\"\n")
        self.gate = self.root / "gate"
        self.gate.write_text(
            (HOST / "ayla-release-gate").read_text()
            .replace("$EUID == 0 && ", "")
            .replace("/etc/ayla-release", str(self.state))
            .replace("== 0:600", f"== {os.geteuid()}:600")
            .replace("/usr/bin/git", f"/usr/bin/bash {fake_git}")
            .replace("/usr/bin/systemctl", f"/usr/bin/bash {fake_systemctl}")
            .replace("/usr/bin/readlink", f"/usr/bin/bash {fake_readlink}")
            .replace("/usr/bin/docker", f"/usr/bin/bash {fake_docker}")
            .replace("/opt/ayla/locks/prod.lock", str(self.production_lock))
            .replace("flock -w 120 7", "flock -w 0 7")
        )
        self.forced = self.root / "forced"
        self.forced.write_text((HOST / "ayla-release-ssh").read_text().replace("/usr/bin/sudo", f"/usr/bin/bash {fake_sudo}"))
        self.marker = self.state / "auto-enabled"

    def _stub(self, name, body):
        path = self.root / name
        path.write_text("#!/bin/bash\n" + body)
        path.chmod(0o700)
        return path

    def _assert_reply(self, command, reply, sha=SHA, code=0, **extra_env):
        result = subprocess.run(
            ["bash", str(self.gate), command, sha],
            env={**self.env, **extra_env}, text=True, capture_output=True, timeout=5,
        )
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertIn(reply, result.stdout or result.stderr)

    def _enable(self):
        self.marker.write_text("enabled\n")
        self.marker.chmod(0o600)

    def test_disabled_and_bad_marker(self):
        self._assert_reply("autodeploy", "RELEASE_AUTO_DISABLED")
        self._enable()
        self.marker.chmod(0o644)
        self._assert_reply("autodeploy", "RELEASE_AUTO_DISABLED")
        other = self.state / "other"
        self.marker.rename(other)
        other.chmod(0o600)
        self.marker.symlink_to(other)
        self._assert_reply("autodeploy", "RELEASE_AUTO_DISABLED")

    def test_stale_and_unavailable_main_fail_without_dispatch(self):
        self._enable()
        self._assert_reply("autodeploy", "RELEASE_SUPERSEDED", OLD)
        self._assert_reply("autodeploy", "", code=74, FAKE_GIT_UNREACHABLE="1")
        self.assertFalse((self.state / "calls").exists())

    def test_automatic_request_deduplicates_and_reports_superseded(self):
        self._enable()
        self._assert_reply("autodeploy", "RELEASE_QUEUED")
        self._assert_reply("autodeploy", "RELEASE_ALREADY_REQUESTED")
        self.assertEqual((self.state / "calls").read_text().count("start --no-block"), 1)
        self.assertEqual((self.state / f"request-{SHA}").read_text(), "autodeploy\n")
        (self.state / f"superseded-{SHA}").touch()
        self._assert_reply("status", "RELEASE_SUPERSEDED")

    def test_unhealthy_baseline_prevents_automatic_activation(self):
        self._enable()
        (self.state / f"request-{SHA}").write_text("autodeploy\n")
        self._assert_reply("run", "requires a healthy, consistent current release", code=74)

    def test_environment_watcher_lock_prevents_concurrent_activation(self):
        import fcntl

        self._enable()
        (self.state / f"request-{SHA}").write_text("autodeploy\n")
        with self.production_lock.open("r") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self._assert_reply("run", "", code=75)
        self._assert_reply("run", "requires a healthy, consistent current release", code=74)

    def test_pending_manual_approval_remains_distinct(self):
        self._enable()
        (self.state / "approved-sha").write_text(OLD + "\n")
        self._assert_reply("autodeploy", "RELEASE_BUSY")
        self._assert_reply("deploy", "RELEASE_NOT_AUTHORIZED", code=77)
        self._assert_reply("deploy", "RELEASE_QUEUED", OLD)
        self._assert_reply("deploy", "RELEASE_ALREADY_REQUESTED", OLD, 76)

    def test_forced_command_allowlist(self):
        for command, code in [
            ("preflight", 0), (f"autodeploy {SHA}", 0), (f"deploy {SHA}", 0), (f"status {SHA}", 0),
            ("bash", 126), (f"run {SHA}", 126), (f"autodeploy {SHA} ; id", 126),
        ]:
            with self.subTest(command=command):
                r = subprocess.run(
                    ["bash", str(self.forced)], text=True, capture_output=True, timeout=5,
                    env={**self.env, "SSH_ORIGINAL_COMMAND": command},
                )
                self.assertEqual(r.returncode, code, r.stderr)


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux file flags required")
class EnvReceiptTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.config = self.root / "config"
        self.state = self.root / "watcher"
        self.config.mkdir(mode=0o750)
        self.state.mkdir(mode=0o700)
        self.env = self.config / "prod.env"
        self.baseline = self.state / "prod.env"
        self.cookies = self.state / "cookies.txt"
        self.staging = self.state / "staging.env"
        for path, content, mode in [
            (self.env, b"TEST_VALUE=redacted\n", 0o640),
            (self.baseline, b"0" * 64 + b"\n", 0o600),
            (self.cookies, b"cookie baseline\n", 0o600),
            (self.staging, b"staging baseline\n", 0o600),
        ]:
            path.write_bytes(content)
            path.chmod(mode)
        spec = importlib.util.spec_from_file_location("ayla_env_receipt", HOST / "ayla-env-receipt.py")
        self.receipt = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.receipt)
        self.uid = os.getuid()

    def test_receipt_updates_only_prod_digest(self):
        value = self.receipt.capture(self.env, self.uid)
        self.assertNotIn("TEST_VALUE", value)
        self.assertTrue(self.receipt.record(value, self.env, self.state, self.uid))
        self.assertEqual(self.baseline.read_text(), hashlib.sha256(self.env.read_bytes()).hexdigest() + "\n")
        self.assertEqual(self.cookies.read_bytes(), b"cookie baseline\n")
        self.assertEqual(self.staging.read_bytes(), b"staging baseline\n")
        self.assertEqual(self.baseline.stat().st_mode & 0o777, 0o600)

    def test_env_change_and_even_replacement_with_same_bytes_is_not_acknowledged(self):
        value = self.receipt.capture(self.env, self.uid)
        before = self.env.read_bytes()
        self.env.write_bytes(b"TEST_VALUE=other\n")
        self.assertFalse(self.receipt.record(value, self.env, self.state, self.uid))
        replacement = self.config / "replacement"
        replacement.write_bytes(before)
        replacement.chmod(0o640)
        replacement.replace(self.env)
        self.assertFalse(self.receipt.record(value, self.env, self.state, self.uid))
        self.assertEqual(self.baseline.read_bytes(), b"0" * 64 + b"\n")

    def test_unsafe_baseline_paths_are_not_acknowledged(self):
        value = self.receipt.capture(self.env, self.uid)
        pointed = self.state / "pointed"
        self.baseline.rename(pointed)
        self.baseline.symlink_to(pointed)
        self.assertFalse(self.receipt.record(value, self.env, self.state, self.uid))
        self.assertEqual(pointed.read_bytes(), b"0" * 64 + b"\n")
        self.baseline.unlink()
        pointed.rename(self.baseline)
        self.baseline.chmod(0o666)
        self.assertFalse(self.receipt.record(value, self.env, self.state, self.uid))

    def test_only_explicit_setgid_config_group_may_write_directory(self):
        self.config.chmod(0o2770)
        gid = self.config.stat().st_gid
        self.assertEqual(self.env.stat().st_gid, gid)
        with self.assertRaises(ValueError):
            self.receipt.capture(self.env, self.uid, gid + 1)
        value = self.receipt.capture(self.env, self.uid, gid)
        self.assertTrue(self.receipt.record(value, self.env, self.state, self.uid, gid))
        self.config.chmod(0o0770)
        with self.assertRaises(ValueError):
            self.receipt.capture(self.env, self.uid, gid)


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash"), "Linux with bash required")
class LavalinkReadinessTest(unittest.TestCase):
    def run_readiness(self, scenario):
        engine = (REPO / "scripts" / "deploy-remote.sh").read_text()
        readiness = engine.split("wait_for_health() {\n", 1)[1].split("\nrestore_previous_release()", 1)[0]
        harness = r'''
set -euo pipefail
environment=prod
ticks=0
sleep() { [[ "$1" == 5 ]]; (( ticks+=1 )); }
docker() {
    case "$4" in
        ayla-prod-bot)
            if [[ "$1" != inspect ]]; then exit 99; fi
            if [[ "$SCENARIO" == bot_stalled ]]; then echo 'running starting'; else echo 'running healthy'; fi
            ;;
        ayla-prod-site-api) echo 'running healthy' ;;
        ayla-prod-lavalink)
            case "$SCENARIO" in
                cold)
                    if (( ticks >= 45 )); then echo 'running healthy'; else echo 'running starting'; fi
                    ;;
                timeout) echo 'running starting' ;;
                unhealthy) echo 'running unhealthy' ;;
                exited) echo 'exited starting' ;;
                dead) echo 'dead starting' ;;
                *) exit 99 ;;
            esac
            ;;
        *) exit 99 ;;
    esac
}
'''
        script = harness + "\nwait_for_health() {\n" + readiness
        script += '\nif wait_for_health; then result=0; else result=$?; fi\nprintf "%s %s\\n" "$result" "$ticks"\n'
        return subprocess.run(
            ["bash", "-e", "-c", script], env={**os.environ, "SCENARIO": scenario},
            text=True, capture_output=True, check=True, timeout=5,
        )

    def test_slow_but_healthy_lavalink_passes_after_original_budget(self):
        result = self.run_readiness("cold")
        self.assertEqual(result.stdout.strip(), "0 45")

    def test_lavalink_has_finite_five_minute_polling_budget(self):
        result = self.run_readiness("timeout")
        self.assertEqual(result.stdout.strip(), "1 60")
        self.assertIn("lavalink timed out", result.stderr)

    def test_genuinely_unhealthy_or_terminated_lavalink_fails_immediately(self):
        for status in ("unhealthy", "exited", "dead"):
            with self.subTest(status=status):
                result = self.run_readiness(status)
                self.assertEqual(result.stdout.strip(), "1 0")
                self.assertIn("lavalink failed readiness", result.stderr)

    def test_bot_budget_and_lavalink_probe_are_not_relaxed(self):
        result = self.run_readiness("bot_stalled")
        self.assertEqual(result.stdout.strip(), "1 23")
        self.assertIn("bot timed out", result.stderr)
        lavalink = (REPO / "deploy" / "compose.yml").read_text().split("\n  lavalink:\n", 1)[1].split("\n  site-api:", 1)[0]
        for setting in ("Authorization:", "http://127.0.0.1:2333/version", "restart: unless-stopped",
                        "interval: 15s", "timeout: 5s", "retries: 8", "start_period: 3m"):
            self.assertIn(setting, lavalink)
