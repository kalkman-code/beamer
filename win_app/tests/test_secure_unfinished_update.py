import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import uuid

POWERSHELL = shutil.which("powershell.exe") if os.name == "nt" else None
SCRIPT = Path(__file__).resolve().parents[1] / "Manage-SecureDesktop.ps1"

PROBE = r'''
$ErrorActionPreference = 'Stop'
Import-Module Microsoft.PowerShell.Management, Microsoft.PowerShell.Utility
$PSModuleAutoLoadingPreference = 'None'
$tokens = $null; $errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($env:BEAMER_SCRIPT, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'Script syntax errors' }
foreach ($function in $ast.FindAll({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst]}, $true)) {
    . ([scriptblock]::Create($function.Extent.Text))
}
$actions = @{}
$switch = $ast.Find({param($node) $node -is [Management.Automation.Language.SwitchStatementAst] -and
    $node.Condition.Extent.Text -eq '$Action'}, $true)
foreach ($clause in $switch.Clauses) {
    $text = $clause.Item2.Extent.Text
    $actions[$clause.Item1.Extent.Text.Trim("'")] = [scriptblock]::Create($text.Substring(1, $text.Length - 2))
}
$ServiceName = 'SyntheticService'; $RuleName = 'SyntheticRule'
$InstallDir = Join-Path $env:BEAMER_FOLDER 'install'; $StateDir = Join-Path $env:BEAMER_FOLDER 'state'
$GrantFile = Join-Path $StateDir 'grants.dat'; $PreparedFile = Join-Path $StateDir 'prepared-start-type.txt'
$ApprovedKey = 'HKCU:\Software\' + $env:BEAMER_KEY; $UnfinishedValue = 'UnfinishedStartType'
New-Item -ItemType Directory -Path $InstallDir, $StateDir | Out-Null
foreach ($name in 'Set-ProtectedDirectory', 'Assert-ProtectedTree', 'Set-ProtectedFile', 'Set-ProtectedInstallOwners',
    'Invoke-Sc', 'Enable-ApprovedPeerFirewall', 'Get-NetFirewallRule', 'New-NetFirewallRule', 'Disable-NetFirewallRule', 'Remove-NetFirewallRule', 'Set-NetFirewallRule', 'New-Service') {
    Set-Item "function:$name" { }
}
function Get-ApprovedPeerAddresses { '192.0.2.1' }
function Get-CimInstance { 'service' }
function Invoke-CimMethod { @{ReturnValue=0} }
function Get-Service {
    $service = New-Object psobject -Property @{StartType=$script:start; Status='Running'}
    $service | Add-Member ScriptMethod WaitForStatus { } -PassThru
}
function Stop-Service { }
function Start-Service { $script:started = $true }
function Set-Service { param($Name, $StartupType) $script:start = $StartupType }
function Fake-Worker { $global:LASTEXITCODE = 0
    if ($args[0] -eq '--firewall-scope') { '{"granted_ids":["peer"],"peer_ids":["peer"],"source_settings":"x"}' } }
$Executable = Join-Path $InstallDir 'worker.ps1'
[IO.File]::WriteAllText($Executable, 'Fake-Worker @args')
$report = @{}
foreach ($case in ($env:BEAMER_CASES | ConvertFrom-Json)) {
    $script:start = $case.start; $script:started = $false
    [IO.File]::WriteAllText($GrantFile, 'grants')
    if (Test-Path $ApprovedKey) { Remove-Item $ApprovedKey -Recurse }
    foreach ($step in $case.steps) {
        switch ($step) {
            'lose-grants' { Remove-Item -LiteralPath $GrantFile }
            'admin-disables' { $script:start = 'Disabled' }
            default { & $actions[$step] | Out-Null }
        }
    }
    $left = (Get-ItemProperty -LiteralPath $ApprovedKey -Name $UnfinishedValue -ErrorAction SilentlyContinue).$UnfinishedValue
    $report[$case.name] = @($script:start, $script:started, [string]$left)
}
$report | ConvertTo-Json -Compress
'''

CASES = {
    "in use": ("Automatic", ["Prepare", "Install"], ["Automatic", True, ""]),
    "stopped half-way": ("Automatic", ["Prepare"], ["Disabled", False, "Automatic"]),
    "finished by the next Setup": ("Automatic", ["Prepare", "Prepare", "Install"], ["Automatic", True, ""]),
    "finished after three tries": ("Automatic", ["Prepare", "Prepare", "Prepare", "Install"], ["Automatic", True, ""]),
    "approvals gone": ("Automatic", ["Prepare", "lose-grants", "Prepare", "Install"], ["Disabled", False, ""]),
    "off before": ("Disabled", ["Prepare", "Prepare", "Install"], ["Disabled", False, ""]),
    "turned off after a finished update": (
        "Automatic", ["Prepare", "Install", "admin-disables", "Prepare", "Install"], ["Disabled", True, ""]),
    "approvals withdrawn half-way": ("Automatic", ["Prepare", "Disable", "Prepare", "Install"], ["Disabled", False, ""]),
}


@unittest.skipUnless(POWERSHELL, "Windows PowerShell is required")
class UnfinishedUpdateTests(unittest.TestCase):
    def test_only_a_service_in_use_with_its_approvals_comes_back(self):
        key = "BeamerTest-" + uuid.uuid4().hex
        with tempfile.TemporaryDirectory() as folder:
            probe = Path(folder) / "probe.ps1"
            probe.write_text(PROBE, encoding="utf-8")
            environment = {name: value for name, value in os.environ.items() if name.upper() != "PSMODULEPATH"}
            environment.update(BEAMER_SCRIPT=str(SCRIPT), BEAMER_FOLDER=folder, BEAMER_KEY=key, BEAMER_CASES=json.dumps(
                [{"name": name, "start": start, "steps": steps} for name, (start, steps, _) in CASES.items()]))
            try:
                result = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(probe)],
                                        env=environment, capture_output=True, text=True, timeout=90)
            finally:
                subprocess.run(["reg", "delete", "HKCU\\Software\\" + key, "/f"], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout.strip().splitlines()[-1])
        for name, (_, _, expected) in CASES.items():
            with self.subTest(name=name):
                self.assertEqual(report[name], expected)

    def test_unticked_secure_desktop_is_not_brought_back(self):
        setup = (SCRIPT.parent / "Beamer-Setup.iss").read_text(encoding="utf-8")
        prepare = setup[setup.index("function PrepareToInstall"):setup.index("function OperationFailure")]
        self.assertIn("RunSecureAction(SecureAction('Prepare'))", prepare)
        self.assertIn("/BEAMERSECUREOFF=1", setup[setup.index("function RunMachinePass"):])
        script = SCRIPT.read_text(encoding="utf-8")
        branch = script[script.index("    'Prepare' {"):script.index("    'Stop' {")]
        self.assertLess(branch.index("if ($KeepOff) { $startType = 'Disabled' }"), branch.index("Save-UnfinishedUpdate $startType"))


if __name__ == "__main__":
    unittest.main()
