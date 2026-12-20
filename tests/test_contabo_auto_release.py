"""Isolated regression tests for Contabo automatic and manual release dispatch."""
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
            .replace("/usr/bin/git", str(fake_git))
            .replace("/usr/bin/systemctl", str(fake_systemctl))
            .replace("/usr/bin/readlink", str(fake_readlink))
            .replace("/usr/bin/docker", str(fake_docker))
            .replace("/opt/ayla/locks/prod.lock", str(self.production_lock))
            .replace("flock -w 120 7", "flock -w 0 7")
        )
        self.forced = self.root / "forced"
        self.forced.write_text((HOST / "ayla-release-ssh").read_text().replace("/usr/bin/sudo", str(fake_sudo)))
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
