
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest


POWERSHELL = shutil.which("powershell.exe") or shutil.which("pwsh")
SCRIPT = Path(__file__).resolve().parents[1] / "Manage-SecureDesktop.ps1"

RUN = r'''
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($env:BEAMER_SCRIPT, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'Script syntax errors' }
$switch = $ast.Find({param($node) $node -is [Management.Automation.Language.SwitchStatementAst]}, $true)
$clause = @($switch.Clauses | Where-Object { $_.Item1.Extent.Text -like "*'Approve', 'Revoke'*" })
if ($clause.Count -ne 1) { throw 'Permission-change branch not found uniquely' }
$change = [scriptblock]::Create(($clause[0].Item2.Statements | ForEach-Object { $_.Extent.Text }) -join "`n")
if ($env:BEAMER_WHOLE_ARRAYS -eq '1' -and $PSVersionTable.PSVersion.Major -ge 6) {
    function ConvertFrom-Json {
        param([Parameter(ValueFromPipeline)]$InputObject)
        process { Microsoft.PowerShell.Utility\ConvertFrom-Json -InputObject $InputObject -NoEnumerate }
    }
}
function Get-Service {
    param($Name, $ErrorAction)
    $service = [pscustomobject]@{StartType='Automatic'; Status='Running'}
    Add-Member -InputObject $service -MemberType ScriptMethod -Name WaitForStatus -Value { param($Status, $Timeout) }
    return $service
}
foreach ($name in @('Set-ApprovalRecord', 'Remove-ReapprovalRecord', 'Clear-OldGrants')) {
    $function = $ast.Find({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name}, $true)
    . ([scriptblock]::Create($function.Extent.Text))
}
function Assert-ProtectedTree { param($Path, [switch]$Confidential) }
function Get-GrantRuntimeState { }
function Restore-UnchangedGrant { param($State) }
function Stop-OwnedService { $script:order.Add('stop') }
function Get-ApprovedPeerAddresses { param($Path, $Ids) return "address of $Ids" }
function Enable-ApprovedPeerFirewall { param($Addresses) $script:order.Add("rule for $Addresses") }
function Enable-GrantedPeerFirewall { return $true }
function Disable-NetFirewallRule { param($DisplayName, $ErrorAction) $script:order.Add('rule off') }
function Set-Service { param($Name, $StartupType) }
function Start-Service { param($Name) $script:saved.started = $true }
function Test-Path { param($LiteralPath) return $true }
function New-ItemProperty {
    param($Path, $Name, $PropertyType, $Value, [switch]$Force)
    $script:saved[$Name] = @($Value)
}
function Remove-ItemProperty { param($Path, $Name, $ErrorAction) $script:saved[$Name] = $null }
function Get-ItemProperty { param($LiteralPath, $Name, $ErrorAction) return [pscustomobject]@{ $Name = $script:saved[$Name] } }
$script:order = [Collections.Generic.List[string]]::new()
$Executable = {
    $global:LASTEXITCODE = 0
    $script:order.Add($args[0])
    if ($args[0] -eq '--retire') { $env:BEAMER_RETIRE }
    elseif ($args[0] -ne '--can-start') { $global:LASTEXITCODE = [int]$env:BEAMER_REFUSE; if (-not $LASTEXITCODE) { $env:BEAMER_APPROVED } }
}
$ServiceName = $RuleName = $InstallDir = $StateDir = $ApprovedKey = 'Synthetic'
$SettingsPath = 'synthetic.json'
$Action = $env:BEAMER_ACTION
$PeerIds = @('changed')
$script:saved = @{ApprovedPeers=@('untouched'); ReapprovePeers=@($env:BEAMER_REAPPROVE | ConvertFrom-Json); started=$false}
try { . $change | Out-Null } catch { $script:saved.failed = $true }
$script:saved.order = @($script:order)
ConvertTo-Json -InputObject $script:saved -Compress
'''


@unittest.skipUnless(POWERSHELL, "PowerShell is required")
class ApprovalListTests(unittest.TestCase):
    def saved(self, action, approved, whole_arrays, *, retire=None, reapprove=(), refuse=0):
        env = dict(os.environ, BEAMER_SCRIPT=str(SCRIPT), BEAMER_ACTION=action,
                   BEAMER_APPROVED=json.dumps(approved), BEAMER_WHOLE_ARRAYS=str(int(whole_arrays)),
                   BEAMER_RETIRE=json.dumps(retire or {"kept": ["mac"], "retired": []}),
                   BEAMER_REAPPROVE=json.dumps(list(reapprove)), BEAMER_REFUSE=str(refuse))
        result = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", RUN],
                                env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_every_approved_computer_is_saved_as_its_own_entry(self):
        for whole in (False, True):
            for approved in (["mac"], ["mac", "laptop"], ["mac", "laptop", "linux"]):
                with self.subTest(whole_arrays=whole, approved=approved):
                    saved = self.saved("Approve", approved, whole)
                    self.assertEqual((saved["ApprovedPeers"], saved["started"]), (approved, True))

    def test_removing_the_last_computer_clears_the_list(self):
        for whole in (False, True):
            with self.subTest(whole_arrays=whole):
                saved = self.saved("Revoke", [], whole)
                self.assertEqual((saved["ApprovedPeers"], saved["started"]), (None, False))

    def test_only_the_selected_computer_can_reach_the_pc_while_it_is_being_approved(self):
        saved = self.saved("Approve", ["mac"], False)
        self.assertEqual(saved["order"][:6], ["stop", "rule off", "--retire", "rule for address of changed",
                                              "--approve", "rule off"])
        self.assertEqual(self.saved("Revoke", ["mac"], False)["order"][:4],
                         ["stop", "rule off", "--revoke", "rule off"])

    def test_an_old_approval_is_retired_first_and_only_the_answered_computer_leaves_the_list(self):
        saved = self.saved("Approve", ["changed"], False, retire={"kept": [], "retired": ["changed", "laptop"]})
        self.assertEqual((saved["ApprovedPeers"], saved["ReapprovePeers"]), (["changed"], ["laptop"]))
        saved = self.saved("Approve", ["changed"], False, retire={"kept": [], "retired": ["changed", "laptop"]}, refuse=1)
        self.assertTrue(saved["failed"])
        self.assertFalse(saved["started"])
        self.assertEqual((saved["ApprovedPeers"], saved["ReapprovePeers"]), (None, ["changed", "laptop"]))
        self.assertEqual(saved["order"][-2:], ["stop", "rule off"])


if __name__ == "__main__":
    unittest.main()
