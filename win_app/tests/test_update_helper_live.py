import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
for folder in (TESTS, TESTS.parent, TESTS.parents[1]):
    if str(folder) not in sys.path:
        sys.path.append(str(folder))

import update_install

CSC = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
ORDINARY = os.name == "nt" and CSC.is_file() and not ctypes.windll.shell32.IsUserAnAdmin()
OLD, NEW = "9.9.8", "9.9.9"
REOPENED = f"{OLD} --task-start --update-failed {NEW} reset=1"

BEAMER = r'''
using System; using System.IO; using System.Threading;
[assembly: System.Reflection.AssemblyInformationalVersion("@VERSION@")]
class Beamer {
    static int Main(string[] a) {
        string folder = AppDomain.CurrentDomain.BaseDirectory;
        File.AppendAllText(Path.Combine(folder, "trace.txt"), "@VERSION@ " + string.Join(" ", a) +
            " reset=" + Environment.GetEnvironmentVariable("PYINSTALLER_RESET_ENVIRONMENT") + "\n");
        if (a.Length == 0 || a[0] != "--hold") return 0;
        for (int i = 0; i < 1200 && !File.Exists(Path.Combine(folder, "quit")); i++) Thread.Sleep(50);
        return 0;
    }
}
'''

SETUP = r'''
using System; using System.Diagnostics; using System.IO;
[assembly: System.Reflection.AssemblyInformationalVersion("@VERSION@")]
class Setup {
    static int Main(string[] a) {
        string target = null;
        foreach (string s in a) if (s.StartsWith("/UPDATEEXE=")) target = s.Substring(11);
        string folder = Path.GetDirectoryName(target);
        File.AppendAllText(Path.Combine(folder, "setup.txt"), string.Join("|", a) + "\n");
        File.Copy(Environment.GetEnvironmentVariable("BEAMER_FIXTURE_NEW"), target, true);
        File.WriteAllText(Path.Combine(folder, "LICENSE"), "new licence");
        int code = int.Parse(Environment.GetEnvironmentVariable("BEAMER_FIXTURE_EXIT"));
        if (code == 0) Process.Start(new ProcessStartInfo(target, "--task-start --hidden") { UseShellExecute = false });
        return code;
    }
}
'''

SIGNATURE = "$signature = Get-AuthenticodeSignature -LiteralPath $Path\n"
TRUSTED = SIGNATURE + (
    "        $signature = New-Object psobject -Property @{Status='Valid'; SignerCertificate="
    f"(New-Object psobject -Property @{{Thumbprint='{update_install.SIGNER_THUMBPRINT}'}})}}\n")


def compile_program(folder, name, source, version):
    code = folder / f"{name}.cs"
    code.write_text(source.replace("@VERSION@", version), encoding="utf-8")
    built = subprocess.run([str(CSC), "/nologo", "/target:winexe", f"/out:{folder / name}.exe", str(code)],
                           capture_output=True, text=True, timeout=60)
    if built.returncode:
        raise AssertionError(built.stdout + built.stderr)
    return folder / f"{name}.exe"


@unittest.skipUnless(ORDINARY, "Requires Windows, the .NET Framework compiler and an ordinary user token")
class UpdateHelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="beamer-helper-", ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name).resolve()
        cls.old = compile_program(cls.root, "old", BEAMER, OLD)
        cls.new = compile_program(cls.root, "new", BEAMER, NEW)
        cls.setup_program = compile_program(cls.root, "setup", SETUP, NEW)

    def setUp(self):
        self.local = self.root / self._testMethodName
        self.app = self.local / "Beamer"
        self.app.mkdir(parents=True)
        self.running = self.app / "Beamer.exe"
        shutil.copyfile(self.old, self.running)
        (self.app / "LICENSE").write_text("old licence")
        (self.app / "settings.json").write_text("mine")
        verify = update_install._VERIFY.replace(SIGNATURE, TRUSTED)
        self.assertNotEqual(verify, update_install._VERIFY)
        helper = update_install._HELPER.replace(update_install._VERIFY, verify)
        self.assertNotEqual(helper, update_install._HELPER)
        self.enterContext(mock.patch.multiple(update_install, _VERIFY=verify, _HELPER=helper))

    def begin(self, code=0):
        environment = {"LOCALAPPDATA": str(self.local), "BEAMER_FIXTURE_NEW": str(self.new),
                       "BEAMER_FIXTURE_EXIT": str(code)}
        self.enterContext(mock.patch.dict(os.environ, environment))
        self.beamer = subprocess.Popen([str(self.running), "--hold"])
        self.addCleanup(self.beamer.wait, 20)
        self.addCleanup((self.app / "quit").touch)
        for attempt in range(3):
            prepared = update_install.prepare_update(
                self.setup_program, NEW, update_install._sha256(self.setup_program), self.running,
                pid=self.beamer.pid, running_version=OLD)
            try:
                self.assertIs(prepared.launch(), True)
                break
            except update_install.UpdateInstallError as error:
                if attempt == 2 or "did not become ready" not in str(error):
                    raise
        self.assertIsNone(self.beamer.poll())
        return prepared

    def finish(self, prepared, expected_starts=1):
        (self.app / "quit").touch()
        code = prepared._process.wait(timeout=60)
        deadline = time.monotonic() + 10
        while len(self.starts()) < expected_starts and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.3)
        receipt = prepared.receipt_path
        return code, json.loads(receipt.read_text(encoding="utf-8-sig")) if receipt.is_file() else None

    def starts(self):
        return (self.app / "trace.txt").read_text().splitlines()[1:]

    def setups(self):
        path = self.app / "setup.txt"
        return path.read_text().splitlines() if path.is_file() else []

    def assert_old_beamer(self):
        self.assertEqual(self.running.read_bytes(), self.old.read_bytes())
        self.assertEqual((self.app / "LICENSE").read_text(), "old licence")
        self.assertEqual((self.app / "settings.json").read_text(), "mine")

    def test_a_good_update_runs_setup_once_and_starts_the_new_beamer(self):
        prepared = self.begin()
        self.assertEqual(self.finish(prepared), (0, None))
        self.assertEqual(self.running.read_bytes(), self.new.read_bytes())
        self.assertEqual(self.starts(), [f"{NEW} --task-start --hidden reset=1"])
        self.assertEqual(len(self.setups()), 1)
        for switch in ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/RELAUNCH=1", f"/UPDATEEXE={self.running}"):
            self.assertIn(switch, self.setups()[0].split("|"))
        self.assertFalse(prepared.helper.parent.exists())
        self.assertEqual((self.app / "settings.json").read_text(), "mine")

    def test_a_refused_or_failed_setup_puts_the_old_beamer_back_and_opens_it(self):
        for code in (5, 4):
            with self.subTest(code=code):
                for name in ("quit", "trace.txt", "setup.txt"):
                    (self.app / name).unlink(missing_ok=True)
                prepared = self.begin(code)
                self.assertEqual(self.finish(prepared), (1, {
                    "status": "failed", "error": f"The installer returned exit code {code}", "application_restored": True}))
                self.assert_old_beamer()
                self.assertEqual(self.starts(), [REOPENED])
                self.assertEqual(len(self.setups()), 1)

    def test_a_failure_before_setup_opens_the_old_beamer(self):
        prepared = self.begin()
        with (prepared.helper.parent / "previous.zip").open("xb"):
            code, result = self.finish(prepared)
        self.assertEqual((code, result["status"], self.setups()), (1, "failed", []))
        self.assert_old_beamer()
        self.assertEqual(self.starts(), [REOPENED])

    def test_the_new_beamer_opens_when_the_old_one_cannot_be_put_back(self):
        import _winapi
        _winapi.CreateJunction(str(self.root), str(self.app / "link"))
        self.addCleanup(os.rmdir, self.app / "link")
        prepared = self.begin(4)
        code, result = self.finish(prepared)
        self.assertEqual((code, result["status"], result["application_restored"]), (1, "failed", False))
        self.assertIn("rollback", result["error"])
        self.assertEqual(self.running.read_bytes(), self.new.read_bytes())
        self.assertEqual(self.starts(), [f"{NEW} --task-start reset=1"])

    def test_a_beamer_replaced_by_something_else_is_not_started(self):
        prepared = self.begin()
        (self.app / "quit").touch()
        self.beamer.wait(20)
        replaced = False
        for _ in range(200):
            try:
                shutil.copyfile(self.new, self.running)
                replaced = True
                break
            except PermissionError:
                time.sleep(0.01)
        self.assertTrue(replaced)
        code, result = self.finish(prepared, expected_starts=0)
        self.assertEqual(code, 1, result)
        self.assertEqual((self.starts(), self.setups()), ([], []))


if __name__ == "__main__":
    unittest.main()
