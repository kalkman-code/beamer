import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest


MAC_APP = Path(__file__).resolve().parents[2] / "mac_app"
FAKE_KEY_ID = "TEST123456"
FAKE_ISSUER = "00000000-0000-0000-0000-000000000001"
FAKE_TOOL = """#!/usr/bin/env python3
import json, os, pathlib, sys

args = sys.argv[1:]
tool = pathlib.Path(sys.argv[0]).name
with open(os.environ["TEST_ARGV"], "a") as log:
    log.write(json.dumps([tool, *args]) + "\\n")
mode = os.environ["TEST_MODE"]
assert args[:2] in (["notarytool", "history"], ["notarytool", "submit"])
path = pathlib.Path(args[args.index("--key") + 1])
assert path == pathlib.Path(os.environ["TEST_KEY"])
assert args[args.index("--key-id") + 1] == "TEST123456"
assert args[args.index("--issuer") + 1] == "00000000-0000-0000-0000-000000000001"
key = pathlib.Path(os.environ["TEST_KEY"]).read_bytes()
print(key.decode(), file=sys.stderr)
if args[1] == "history":
    print("Successfully received submission history.")
    print("  id: 00000000-0000-0000-0000-000000000001")
    print("  id: 00000000-0000-0000-0000-000000000002")
    print(key.decode())
    sys.exit(mode == "history-failure")

assert args[2] == "Beamer.zip" and args[-3:] == ["--wait", "--output-format", "json"]
if mode == "invalid-response":
    print(key.decode())
else:
    print(json.dumps({"status": "Invalid" if mode == "rejected" else "Accepted", "message": key.decode()}))
"""


class Notarisation(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        for name in ("bin", "home/.appstoreconnect/private_keys", "tmp", "logs"):
            (self.root / name).mkdir(parents=True)
        self.logs = self.root / "logs"
        self.payloads = [secrets.token_hex(32).encode() for _ in range(2)]
        key = self.root / "home/.appstoreconnect/private_keys/AuthKey_TEST123456.p8"
        self.key_bytes = b"\n".join(self.payloads) + b"\n"
        key.write_bytes(self.key_bytes)
        key.chmod(0o600)
        self.argv = self.logs / "argv.jsonl"
        trace = self.root / "trace.sh"
        trace.write_text("set -x\n")
        metadata = self.root / "home/.appstoreconnect"
        (metadata / "key_id").write_text(FAKE_KEY_ID)
        (metadata / "issuer_id").write_text(FAKE_ISSUER)
        self.bash = "/bin/bash"
        for name in ("xcrun",):
            path = self.root / "bin" / name
            path.write_text(FAKE_TOOL)
            path.chmod(0o700)
        self.env = {
            "PATH": f"{self.root / 'bin'}:{Path(sys.executable).parent}:{os.defpath}",
            "HOME": str(self.root / "home"),
            "TMPDIR": str(self.root / "tmp"),
            "BASH_ENV": str(trace),
            "TEST_KEY": str(key),
            "TEST_ARGV": str(self.argv),
        }
        if sys.platform == "win32":
            git = shutil.which("git")
            self.assertIsNotNone(git, "Git for Windows provides the Bash fixture")
            self.bash = str(Path(git).resolve().parent.parent / "bin" / "bash.exe")
            self.assertTrue(Path(self.bash).is_file(), "Git for Windows Bash is missing")
            bin_dir = self.root / "bin"
            (bin_dir / "xcrun.py").write_text(FAKE_TOOL)
            (bin_dir / "xcrun").write_text(
                '#!/bin/bash\nexec "$TEST_PYTHON" "$TEST_BIN/xcrun.py" "$@"\n',
                newline="\n",
            )
            # MSYS pipes expect LF even when the test uses a native Windows Python.
            (bin_dir / "python3").write_text(
                '#!/bin/bash\nset -o pipefail\n'
                '"$TEST_PYTHON" "$@" | tr -d "\\r"\n',
                newline="\n",
            )
            trace.write_text(
                'export PATH="$(/usr/bin/cygpath -u "$TEST_BIN"):/usr/bin:/bin"\nset -x\n',
                newline="\n",
            )
            self.env.update(
                SystemRoot=os.environ["SystemRoot"], PATH=os.defpath,
                HOME=(self.root / "home").as_posix(),
                BASH_ENV=trace.as_posix(), TEST_BIN=bin_dir.as_posix(), TEST_PYTHON=Path(sys.executable).as_posix(),
            )

    def run_notary(self, script, args, *, mode="success"):
        self.argv.unlink(missing_ok=True)
        result = subprocess.run(
            [self.bash, (MAC_APP / script).as_posix(), *args], cwd=self.root,
            env={**self.env, "TEST_MODE": mode}, capture_output=True, timeout=15,
        )
        captures = {"stdout": result.stdout, "stderr": result.stderr}
        captures.update({path.name: path.read_bytes() for path in self.logs.iterdir()})
        for name, data in captures.items():
            self.assertNotIn(
                self.key_bytes,
                data,
                f"Synthetic key leaked into {name}",
            )
            for payload in self.payloads:
                for start in range(len(payload) - 11):
                    self.assertFalse(payload[start:start + 12] in data, f"Synthetic key leaked into {name}")
        self.assertNotIn(b"+ xcrun ", result.stderr)
        self.assertEqual(list((self.root / "tmp").iterdir()), [], "Notarisation staging was left behind")
        return result, self.argv.read_text() if self.argv.is_file() else ""

    def test_preflight_uses_private_file_without_leaking(self):
        result, argv = self.run_notary("notarise.sh", ["history"])
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"Notarisation preflight passed (2 submissions).\n")
        self.assertIn('"notarytool", "history"', argv)

    def test_preflight_failure_keeps_child_output_private(self):
        result, argv = self.run_notary("notarise.sh", ["history"], mode="history-failure")
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"Notarisation preflight failed.", result.stderr)
        self.assertIn('"notarytool", "history"', argv)

    def test_missing_key_file_fails_before_invoking_notarytool(self):
        (self.root / "home/.appstoreconnect/private_keys/AuthKey_TEST123456.p8").unlink()
        result, argv = self.run_notary("notarise.sh", ["history"])
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"The notarisation key file is missing or unreadable", result.stderr)
        self.assertEqual(argv, "")

    def test_missing_metadata_fails_before_invoking_notarytool(self):
        (self.root / "home/.appstoreconnect/key_id").unlink()
        result, argv = self.run_notary("notarise.sh", ["history"])
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stderr.startswith(b"Set the notarisation Key ID and issuer"))
        self.assertEqual(argv, "")

    def test_submission_requires_acceptance_and_keeps_response_private(self):
        for mode, expected_exit in (("success", 0), ("rejected", 1), ("invalid-response", 1)):
            with self.subTest(mode=mode):
                result, argv = self.run_notary("notarise.sh", ["submit", "Beamer.zip"], mode=mode)
                self.assertEqual(result.returncode, expected_exit)
                self.assertIn('"notarytool", "submit"', argv)

    def test_leak_check_fails_on_a_planted_key(self):
        planted = self.root / "logs/planted.log"
        planted.write_bytes(self.key_bytes)
        with self.assertRaisesRegex(AssertionError, "Synthetic key leaked into planted.log"):
            data = planted.read_bytes()
            self.assertNotIn(self.key_bytes, data,
                             "Synthetic key leaked into planted.log")


if __name__ == "__main__":
    unittest.main()
