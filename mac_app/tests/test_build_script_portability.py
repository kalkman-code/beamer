"""Build scripts must work on an Intel Mac, with a newer lipo, and from a source zip with no git history."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]


class BuildScriptPortabilityTests(unittest.TestCase):
    def test_opus_configure_builds_for_the_host_architecture(self):
        script = (APP / "toolchain.sh").read_text(encoding="utf-8")
        self.assertNotIn("--build=arm64-apple-darwin", script)
        self.assertIn('--build="$(uname -m)-apple-darwin"', script)

    def test_lipo_verify_arch_takes_the_file_first(self):
        for name in ("toolchain.sh", "build_dmg.sh"):
            script = (APP / name).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"lipo\s+-verify_arch", script), name)
            self.assertIn("-verify_arch", script, name)

    def test_local_build_without_git_history_gets_a_numeric_build(self):
        script = (APP / "build_dmg.sh").read_text(encoding="utf-8")
        line = next(line for line in script.splitlines()
                    if "rev-list --count HEAD" in line and "2>/dev/null" in line)
        bash = shutil.which("bash")
        git = shutil.which("git")
        if not bash or not git:
            self.skipTest("Bash and git are required")
        with tempfile.TemporaryDirectory() as directory:
            source = f'PROJECT_DIR="{directory}"\n{line.strip()}\nprintf "%s" "$BEAMER_BUILD"\n'
            result = subprocess.run([bash, "-c", source], check=True, capture_output=True, text=True,
                                    env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                                         "GIT_CEILING_DIRECTORIES": str(Path(directory).parent)})
        self.assertEqual(result.stdout, "0")


if __name__ == "__main__":
    unittest.main()
