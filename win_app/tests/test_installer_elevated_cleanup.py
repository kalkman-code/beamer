import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

WIN_APP = Path(__file__).resolve().parents[1]
SETUP = (WIN_APP / "Beamer-Setup.iss").read_text(encoding="utf-8")
MAINTENANCE = WIN_APP / "Install-Maintenance.ps1"
SYSTEM = Path(os.environ.get("SystemRoot", r"C:\Windows"))
CSC = SYSTEM / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
POWERSHELL = SYSTEM / "System32/WindowsPowerShell/v1.0/powershell.exe"
USER = "S-1-5-21-1000-2000-3000-1001"
CLEARED, LEFT, REFUSED = "0", "20", "21"

STUB = r'''
using System; using System.IO;
class Stub {
    static int Main(string[] a) {
        string own = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
        string set = "";
        foreach (string name in new[] {"LOCALAPPDATA", "TEMP", "TMP", "APPDATA", "USERPROFILE"})
            set += "|" + (Environment.GetEnvironmentVariable(name) == own);
        File.AppendAllText(@"TRACE", string.Join(" ", a) + "|" + own + set + "|" +
            (Environment.GetEnvironmentVariable("QT_PLUGIN_PATH") ?? "clean") + "\n");
        return CODE;
    }
}
'''


@unittest.skipUnless(os.name == "nt" and CSC.is_file(), "Requires Windows PowerShell and the .NET Framework compiler")
class ElevatedCleanupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="beamer-elevated-", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.trace = self.root / "trace.txt"
        self.base = self.root / "Program Files/Beamer/Maintenance"
        self.protected = self.base / USER
        self.protected.mkdir(parents=True)
        self.profile = self.root / "profile"
        self.copies = self.profile / "AppData/Local/Beamer/Runtime"
        (self.copies / "_MEI000010002").mkdir(parents=True)
        self.app = self.profile / "AppData/Local/Beamer/Beamer.exe"
        self.program()

    def program(self, code=0, record=True):
        source = self.root / "stub.cs"
        source.write_text(STUB.replace("TRACE", str(self.trace)).replace("CODE", str(code)), encoding="utf-8")
        subprocess.run([str(CSC), "/nologo", "/target:winexe", f"/out:{self.app}", str(source)],
                       check=True, capture_output=True, timeout=60)
        if record:
            (self.protected / "Beamer.sha256").write_text(hashlib.sha256(self.app.read_bytes()).hexdigest())

    def clear(self, script_root=None, status="Valid", thumbprint="$script:BeamerSignerThumbprint"):
        quote = lambda value: "'" + str(value).replace("'", "''") + "'"
        probe = self.root / "probe.ps1"
        probe.write_text(f"""$ErrorActionPreference = 'Stop'
. {quote(MAINTENANCE)}
function Get-BeamerMaintenanceBase {{ return {quote(self.base)} }}
function Get-BeamerProfileImagePath([string]$UserSid) {{ return {quote(self.profile)} }}
function New-BeamerProtectedFolder {{
    $path = Join-Path {quote(self.base.parent)} 'Cleanup-test'
    [IO.Directory]::CreateDirectory($path) | Out-Null
    return $path
}}
function Get-AuthenticodeSignature([string]$LiteralPath) {{
    if ($LiteralPath -ieq {quote(self.app)}) {{ throw 'The copy must be checked' }}
    return [pscustomobject]@{{ Status = '{status}'; SignerCertificate = [pscustomobject]@{{ Thumbprint = {thumbprint} }} }}
}}
$answer = @(Clear-BeamerUnpackedCopies -ExePath {quote(self.app)} -UserSid '{USER}' -ScriptRoot {quote(script_root or self.protected)})
if ($answer.Count -ne 1) {{ throw "Returned $($answer.Count) values" }}
[Console]::Out.WriteLine("answer=$answer")
""", encoding="utf-8-sig")
        environment = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
        result = subprocess.run([str(POWERSHELL), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                 "-File", str(probe)], env=environment | {"QT_PLUGIN_PATH": str(self.profile)},
                                capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.base.parent / "Cleanup-test").exists(), result.stdout)
        return result.stdout.split("answer=")[1].strip()

    def runs(self):
        return self.trace.read_text().splitlines() if self.trace.is_file() else []

    def test_runs_a_protected_copy_for_one_user_with_its_own_environment(self):
        self.assertEqual(self.clear(), CLEARED)
        folder = self.base.parent / "Cleanup-test"
        self.assertEqual(self.runs(), [
            f"--clear-unpacked-copies --user-sid {USER}|{folder}|True|True|True|True|True|clean"])

    def test_every_result_is_reported(self):
        for code, answer in ((1, LEFT), (2, REFUSED), (7, REFUSED)):
            with self.subTest(code=code):
                self.program(code)
                self.assertEqual(self.clear(), answer)

    def test_a_file_the_user_replaced_is_never_run(self):
        self.program(code=3, record=False)
        self.assertEqual(self.clear(), REFUSED)
        self.assertEqual(self.runs(), [])

    def test_a_copy_without_our_signature_is_never_run(self):
        self.assertEqual(self.clear(status="NotSigned"), REFUSED)
        self.assertEqual(self.clear(thumbprint="'0000'"), REFUSED)
        self.assertEqual(self.runs(), [])

    def test_no_record_of_the_shipped_file_runs_nothing(self):
        (self.protected / "Beamer.sha256").unlink()
        self.assertEqual(self.clear(), REFUSED)
        self.assertEqual(self.runs(), [])

    def test_nothing_left_or_an_unprotected_script_runs_nothing(self):
        self.assertEqual(self.clear(script_root=self.app.parent), CLEARED)
        shutil.rmtree(self.copies / "_MEI000010002")
        self.assertEqual(self.clear(), CLEARED)
        self.assertEqual(self.runs(), [])


class ElevatedCleanupSetupTests(unittest.TestCase):
    def test_protected_folder_admits_administrators_and_windows_only(self):
        source = MAINTENANCE.read_text(encoding="utf-8")
        folder = source[source.index("function New-BeamerProtectedFolder"):]
        folder = folder[:folder.index("\n}")]
        self.assertIn("'O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)'", folder)
        self.assertIn("CreateDirectory($path, $acl)", folder)

    def test_clean_up_runs_only_at_uninstall_before_the_protected_script_goes(self):
        source = MAINTENANCE.read_text(encoding="utf-8")
        entry = source[source.index("if ($MyInvocation.InvocationName -ne '.')"):]
        removal = entry[entry.index("if ($Remove) {"):entry.index("} else {", entry.index("if ($Remove) {"))]
        self.assertEqual(entry.count("Clear-BeamerUnpackedCopies"), 1)
        self.assertLess(removal.index("Remove-BeamerSharedComponents"), removal.index("Clear-BeamerUnpackedCopies"))
        self.assertLess(removal.index("Clear-BeamerUnpackedCopies"), removal.index("Remove-BeamerProtectedMaintenanceCopy"))
        self.assertIn("exit $cleanup", removal)

    def test_setup_records_the_shipped_beamer_in_its_administrator_pass(self):
        self.assertIn('#define BeamerExeHash GetSHA256OfFile(AddBackslash(DistDir) + "Beamer.exe")', SETUP)
        steps = SETUP[SETUP.index("procedure RunMachineSteps;"):SETUP.index("function RunMachinePass(")]
        self.assertIn(r"{commonpf64}\Beamer\Maintenance\') + InstallingUserSid + '\Beamer.sha256', '{#BeamerExeHash}'", steps)

    def test_an_unfinished_clean_up_never_fails_the_uninstall(self):
        removal = SETUP[SETUP.index("procedure RemoveMachineMaintenance("):SETUP.index("procedure ClearUnpackedCopies;")]
        self.assertIn("(ResultCode = 20) or (ResultCode = 21)", removal)
        self.assertIn("ClearUnpackedCopies;\n    if HasCopy then RemoveMachineMaintenance(InstallingUserSid, WithSecureDesktop);", SETUP)


if __name__ == "__main__":
    unittest.main()
