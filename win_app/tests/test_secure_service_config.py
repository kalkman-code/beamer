"""Reconfigure an installed secure desktop service the way Setup does, under Windows PowerShell 5.1.

GitHub #75: an upgrade over an installed service ran `sc.exe config ... binPath= "<exe>" --service`
from Setup's powershell.exe 5.1, which passes that quoted path to sc.exe unescaped. sc.exe printed
its usage, exited 1639 and Setup failed. This runs the production Install branch for an existing
service, unchanged, with only the service-control endpoints replaced: sc.exe by a program that
records the argv Windows gave it, and the CIM calls by recorders. Whichever route the script takes,
the service must receive the quoted path and LocalSystem exactly.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "Manage-SecureDesktop.ps1"
EXECUTABLE = r"C:\Program Files\Beamer Secure Desktop\BeamerSecure.exe"
EXPECTED = {"name": "BeamerSecureDesktop", "binPath": f'"{EXECUTABLE}" --service', "obj": "LocalSystem"}
# The interpreter Setup's [Code] uses (Beamer-Setup.iss, RunSecureAction), then PowerShell 7 if present.
WINDOWS_POWERSHELL = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
SHELLS = [str(WINDOWS_POWERSHELL)] if WINDOWS_POWERSHELL.is_file() else []
if shutil.which("pwsh"):
    SHELLS.append(shutil.which("pwsh"))

ARGV_RECORDER = r'''
using System.IO;
public static class Program {
    public static int Main(string[] args) {
        File.WriteAllText(System.Environment.GetEnvironmentVariable("BEAMER_SC_ARGV"), string.Join("\0", args));
        return 0;
    }
}
'''

HARNESS = r'''
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($env:BEAMER_SC_SCRIPT, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'Script syntax errors' }
$invokeSc = $ast.Find({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Invoke-Sc'}, $true)
$native = "([Environment]::SystemDirectory + '\sc.exe')"
if (-not $invokeSc -or -not $invokeSc.Extent.Text.Contains($native)) { throw 'Production Invoke-Sc changed shape' }
. ([scriptblock]::Create($invokeSc.Extent.Text.Replace($native, "'" + $env:BEAMER_SC_RECORDER + "'")))
$install = $ast.Find({param($n) $n -is [Management.Automation.Language.SwitchStatementAst]}, $true).Clauses |
    Where-Object { $_.Item1.Value -ceq 'Install' }
$existing = $install.Item2.Find({param($n) $n -is [Management.Automation.Language.IfStatementAst] -and
    $n.Clauses[0].Item1.Extent.Text -ceq '-not $service'}, $true)
if (-not $existing -or -not $existing.ElseClause) { throw 'Install no longer has an existing-service branch' }
function Get-CimInstance { param($ClassName, $Filter) [pscustomobject]@{ClassName = $ClassName; Filter = $Filter} }
function Invoke-CimMethod {
    param($InputObject, $MethodName, $Arguments)
    $script:cim = @{class = $InputObject.ClassName; filter = $InputObject.Filter; method = $MethodName;
                    path = $Arguments.PathName; start = $Arguments.StartName; keys = @($Arguments.Keys | Sort-Object)}
    [pscustomobject]@{ReturnValue = 0}
}
$ServiceName = 'BeamerSecureDesktop'
$Executable = $env:BEAMER_SC_EXECUTABLE
$script:cim = $null
$failure = $null
try { . ([scriptblock]::Create(($existing.ElseClause.Statements | ForEach-Object { $_.Extent.Text }) -join "`n")) }
catch { $failure = $_.Exception.Message }
@{cim = $script:cim; failure = $failure; version = $PSVersionTable.PSVersion.ToString()} | ConvertTo-Json -Compress -Depth 4
'''


def sc_config(argv):
    """What `sc.exe config` would set from its argv: the service and each `option= value` pair."""
    if len(argv) < 2 or argv[0].lower() != "config" or len(argv) % 2:
        return None
    pairs = {}
    for option, value in zip(argv[2::2], argv[3::2]):
        if not option.endswith("="):
            return None
        pairs[option[:-1]] = value
    return {"name": argv[1], **pairs}


@unittest.skipUnless(sys.platform == "win32" and SHELLS, "Windows PowerShell is required")
class ExistingServiceConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.recorder = Path(cls.directory.name) / "argv-recorder.exe"
        compiled = subprocess.run(
            [str(WINDOWS_POWERSHELL) if WINDOWS_POWERSHELL.is_file() else SHELLS[0], "-NoProfile", "-NonInteractive",
             "-Command", "Add-Type -TypeDefinition $env:BEAMER_SC_SOURCE -OutputAssembly $env:BEAMER_SC_RECORDER "
                         "-OutputType ConsoleApplication"],
            env=dict(os.environ, BEAMER_SC_SOURCE=ARGV_RECORDER, BEAMER_SC_RECORDER=str(cls.recorder)),
            capture_output=True, text=True, timeout=120)
        if compiled.returncode or not cls.recorder.is_file():
            raise RuntimeError(f"Could not build the argv recorder: {compiled.stderr}")

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def configure(self, shell):
        argv_file = Path(self.directory.name) / "sc-argv.txt"
        argv_file.unlink(missing_ok=True)
        run = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", HARNESS],
            env=dict(os.environ, BEAMER_SC_SCRIPT=str(SCRIPT), BEAMER_SC_RECORDER=str(self.recorder),
                     BEAMER_SC_ARGV=str(argv_file), BEAMER_SC_EXECUTABLE=EXECUTABLE),
            capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr)
        outcome = json.loads(run.stdout.strip().splitlines()[-1])
        native = argv_file.read_text(encoding="utf-8").split("\0") if argv_file.exists() else None
        return outcome, native

    def test_the_installed_service_gets_the_quoted_path_and_localsystem(self):
        for shell in SHELLS:
            with self.subTest(shell=shell):
                outcome, native = self.configure(shell)
                self.assertIsNone(outcome["failure"], (outcome, native))
                cim = outcome["cim"]
                if cim is not None:
                    self.assertIsNone(native, "The CIM route must not also run sc.exe config")
                    self.assertEqual((cim["class"], cim["method"], cim["keys"]),
                                     ("Win32_Service", "Change", ["PathName", "StartName"]))
                    configured = {"name": cim["filter"].removeprefix("Name='").removesuffix("'"),
                                  "binPath": cim["path"], "obj": cim["start"]}
                else:
                    configured = sc_config(native or [])
                self.assertEqual(configured, EXPECTED, (outcome["version"], native))


if __name__ == "__main__":
    unittest.main()
