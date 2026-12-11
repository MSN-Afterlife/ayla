import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import unittest


ENGINE = (Path(__file__).resolve().parents[1] / "scripts" / "deploy-remote.sh").read_text()


class ReleaseHealthGateTests(unittest.TestCase):
    def test_audio_failure_blocks_activation_and_rollback_health(self):
        wait = re.search(r'^wait_for_health\(\) \{.*?^\}', ENGINE, re.M | re.S).group()
        script = '''
set -euo pipefail
environment=prod
docker() {
  [[ "$1" == inspect ]] || return 1
  case "${@: -1}" in
      ayla-prod-bot|ayla-prod-site-api) echo healthy ;;
      ayla-prod-lavalink) echo "$AUDIO_STATUS" ;;
      *) return 1 ;;
  esac
}
''' + wait + '\nwait_for_health\n'
        for audio, expected in (("healthy", 0), ("unhealthy", 1)):
            with self.subTest(audio=audio):
                result = subprocess.run(
                    ["bash", "-c", script],
                    env={**os.environ, "AUDIO_STATUS": audio},
                    check=False, capture_output=True,
                )
                self.assertEqual(result.returncode, expected, result.stderr.decode())

    def test_only_public_audio_template_becomes_container_readable(self):
        mode_fix = re.search(
            r'^lavalink_config=.*?^chmod 0644 -- "\$lavalink_config"$',
            ENGINE, re.M | re.S,
        ).group()
        with tempfile.TemporaryDirectory() as temp:
            release = Path(temp)
            target = release / "deploy" / "lavalink" / "application.yml"
            target.parent.mkdir(parents=True)
            target.write_text('password: "${LAVALINK_PASSWORD}"\n')
            target.chmod(0o600)
            unrelated = release / "private.env"
            unrelated.write_text("EXAMPLE=fixture-only\n")
            unrelated.chmod(0o600)

            def fix():
                return subprocess.run(
                    ["bash", "-eu", "-c",
                     'require_file() { test -f "$1"; };\n' + mode_fix],
                    env={**os.environ, "release_dir": temp},
                    check=False, capture_output=True,
                )

            result = fix()
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
            self.assertEqual(stat.S_IMODE(unrelated.stat().st_mode), 0o600)

            target.unlink()
            target.symlink_to(unrelated)
            self.assertNotEqual(fix().returncode, 0)
            self.assertEqual(stat.S_IMODE(unrelated.stat().st_mode), 0o600)
