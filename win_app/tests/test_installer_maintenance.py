"""Installer checks use mocked mutations and a harmless maintenance handoff stub."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


WIN_APP = Path(__file__).parents[1]
MAINTENANCE = WIN_APP / "Install-Maintenance.ps1"


class InstallerMaintenanceContractTests(unittest.TestCase):
    def test_both_installers_use_one_narrow_maintenance_entry_point(self):
        setup = (WIN_APP / "Beamer-Setup.iss").read_text(encoding="utf-8")
        install = (WIN_APP / "Install-Beamer.ps1").read_text(encoding="utf-8")
        self.assertTrue(MAINTENANCE.is_file(), "The installer-owned maintenance script is missing")
        for source in (setup, install):
            self.assertIn("Invoke-InstallMaintenance.ps1", source)
            self.assertIn("-ExePath", source)
        launcher = (WIN_APP / "Invoke-InstallMaintenance.ps1").read_text(encoding="utf-8")
        self.assertIn("-UserSid", launcher)
        self.assertIn("-Verb RunAs", launcher)
        self.assertIn("-File", launcher)
        self.assertNotIn("-Command", launcher)
        self.assertIn("PrivilegesRequired=lowest", setup)
        self.assertNotIn("Start-Process -FilePath $ExeDestination -WorkingDirectory $InstallDir -Verb RunAs", install)
        self.assertNotIn("New-NetFirewallRule", install)
        self.assertIn('$_.Path -eq $ExeDestination', install)
        self.assertNotIn("--uninstall-cleanup", setup)
        updater_run = setup[setup.index('[Run]'):setup.index('[Code]')]
        entries = [line for line in updater_run.splitlines() if line.startswith('Filename:')]
        self.assertEqual(len(entries), 1)
        self.assertIn('WizardSilent and WasInstalled and not IsUpdateRelaunch', setup)
        self.assertIn('Check: IsInteractiveLaunch', entries[0])
        self.assertIn('postinstall skipifsilent', entries[0])
        self.assertIn('Description: "Launch Beamer"', entries[0])
        self.assertIn('Parameters: "--task-start"', entries[0])
        for entry in entries:
            self.assertIn('runasoriginaluser', entry)
        self.assertIn('Parameters: "--task-start"', setup.split('[Icons]')[1].split('[UninstallDelete]')[0])
        self.assertIn("$StartMenuShortcut.Arguments = '--task-start'", install)
        self.assertIn("ExpandConstant('{param:RELAUNCH|0}') = '1'", setup)
        self.assertIn("ExpandConstant('{param:UPDATEEXE|}')", setup)
        self.assertIn('-Remove', setup)

    def test_install_update_and_uninstall_clear_unpacked_copies(self):
        setup = (WIN_APP / "Beamer-Setup.iss").read_text(encoding="utf-8")
        clear = setup[setup.index("procedure ClearUnpackedCopies"):]
        clear = clear[:clear.index("end;\n") + 4]
        self.assertIn("ExpandConstant('{app}\\Beamer.exe'), '--clear-unpacked-copies'", clear)
        self.assertIn("ewWaitUntilTerminated", clear)
        self.assertNotIn("RaiseException", clear)
        uninstall = setup[setup.index("procedure CurUninstallStepChanged"):setup.index("function InitializeMachinePass")]
        self.assertLess(uninstall.index("CheckSignedInUserWith"), uninstall.index("ClearUnpackedCopies;"))
        install = setup[setup.index("procedure CurStepChanged"):]
        self.assertLess(install.index("if MachinePass then begin"), install.index("ClearUnpackedCopies;"))
        self.assertLess(install.index("ClearUnpackedCopies"), install.index("WizardIsTaskSelected('autostart')"))
        self.assertEqual(setup.count('Type: dirifempty; Name: "{localappdata}\\Beamer\\Runtime"'), 1)
        self.assertNotIn('filesandordirs; Name: "{localappdata}\\Beamer\\Runtime', setup)
        entry = (WIN_APP / "kvm_bridge_win.py").read_text(encoding="utf-8")
        self.assertIn('sys.argv[1:2] == ["--clear-unpacked-copies"]', entry)

    def test_elevated_install_and_uninstall_leave_the_admins_runtime_alone(self):
        setup = (WIN_APP / "Beamer-Setup.iss").read_text(encoding="utf-8")
        clear = setup.split("procedure ClearUnpackedCopies;", 1)[1].split("end;", 1)[0]
        self.assertIn("if IsAdmin then Exit;", clear.split("Exec(", 1)[0])
        runtime = next(line for line in setup.splitlines() if line.startswith("Type: dirifempty;")
                       and "Beamer\\Runtime" in line)
        self.assertIn("Check: not IsAdmin", runtime)

    def test_hotspot_rules_are_public_only_for_the_sharing_address(self):
        # GitHub #73: every Public rule names the sharing PC's own 192.168.137.1 and its /24, so
        # an ordinary public network stays closed; removal names every rule repair writes.
        import re
        source = MAINTENANCE.read_text(encoding="utf-8")
        self.assertIn("$script:HotspotLocalAddress = '192.168.137.1'", source)
        self.assertIn("$script:HotspotRemoteAddress = '192.168.137.0/24'", source)
        creates = [line.strip() for line in source.splitlines() if line.strip().startswith("New-NetFirewallRule")]
        self.assertEqual(len(creates), 2)
        for line in creates:
            self.assertIn("-Direction Inbound", line)
            self.assertIn("-Action Allow", line)
            self.assertIn("-Program $ExePath", line)
            profile = re.search(r"-Profile (\w+)", line).group(1)
            self.assertIn(profile, ("Private", "Public"))
            if profile == "Public":
                self.assertIn("-LocalAddress $script:HotspotLocalAddress", line)
                self.assertIn("-RemoteAddress $script:HotspotRemoteAddress", line)
            else:
                self.assertNotIn("Address", line)
        written = set(re.findall(r"Name = '(Beamer [^']+)'", source))
        removal = source[source.index("$script:BeamerFirewallRuleNames"):source.index("function Remove-BeamerFirewall")]
        self.assertEqual(written, set(re.findall(r"'(Beamer [^']+)'", removal)))
        self.assertEqual(len(written), 6)
        import sys
        for path in (str(WIN_APP), str(WIN_APP.parent)):
            if path not in sys.path:
                sys.path.append(path)
        import firewall_win
        self.assertEqual({name for name in written if "Hotspot" in name}, firewall_win.HOTSPOT_RULE_NAMES)

    def test_elevation_cannot_launch_the_app_or_accept_an_arbitrary_command(self):
        self.assertTrue(MAINTENANCE.is_file(), "The installer-owned maintenance script is missing")
        source = MAINTENANCE.read_text(encoding="utf-8")
        self.assertIn("GameInputSvc", source)
        self.assertIn("Restart-Service", source)
        self.assertIn("LeastPrivilege", source)
        self.assertIn("InteractiveToken", source)
        self.assertIn("Register-ScheduledTask", source)
        self.assertNotIn("Start-Process", source)
        self.assertNotIn("Invoke-Expression", source)
        self.assertNotIn("EncodedCommand", source)
        self.assertNotIn("settings.json", source)


@unittest.skipUnless(os.name == "nt", "PowerShell behaviour is checked on Windows")
class MaintenanceBehaviourTests(unittest.TestCase):
    def run_probe(self, probe):
        self.assertTrue(MAINTENANCE.is_file(), "The installer-owned maintenance script is missing")
        path = str(MAINTENANCE).replace("'", "''")
        source = f"$ErrorActionPreference = 'Stop'\n. '{path}'\n" + probe
        with tempfile.TemporaryDirectory(prefix="beamer-maintenance-") as directory:
            script = Path(directory) / "probe.ps1"
            script.write_text(source, encoding="utf-8-sig")
            result = subprocess.run(
                [shutil.which("powershell") or "pwsh", "-NoProfile", "-NonInteractive",
                 "-ExecutionPolicy", "Bypass", "-File", str(script)],
                capture_output=True, text=True, timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_explicit_administrator_preference_survives_upgrade(self):
        self.run_probe(r'''
$script:registered = @()
function Get-BeamerAdministratorPreference($UserSid) { return $true }
function Resolve-BeamerUserSid($Identity) { return $Identity }
function Get-ScheduledTask { param($TaskPath, $ErrorAction)
    return @([pscustomobject]@{ TaskName='Beamer-owner'; TaskPath='\' })
}
function Export-ScheduledTask { param($TaskName, $TaskPath, $ErrorAction)
    return '<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task"><Triggers><LogonTrigger><Enabled>false</Enabled></LogonTrigger></Triggers><Principals><Principal><UserId>S-1-5-21-123</UserId><LogonType>InteractiveToken</LogonType><RunLevel>HighestAvailable</RunLevel></Principal></Principals><Settings><Enabled>false</Enabled></Settings><Actions><Exec><Command>C:\Beamer\Beamer.exe</Command><Arguments>--hidden --keep-this</Arguments></Exec></Actions></Task>'
}
function Register-ScheduledTask { param($TaskName, $TaskPath, $Xml, [switch]$Force, $ErrorAction)
    $script:registered += $Xml
}
Update-BeamerAutostart -ExePath 'C:\Beamer\Beamer.exe' -UserSid 'S-1-5-21-123'
if ($script:registered.Count) { throw 'Upgrade rewrote an opted-in administrator task' }
function Get-BeamerAdministratorPreference($UserSid) { return $null }
Update-BeamerAutostart -ExePath 'C:\Beamer\Beamer.exe' -UserSid 'S-1-5-21-123'
if ($script:registered.Count) { throw 'Lost the per-account task without a registry preference' }
function Get-BeamerAdministratorPreference($UserSid) { return $false }
Update-BeamerAutostart -ExePath 'C:\Beamer\Beamer.exe' -UserSid 'S-1-5-21-123'
if ($script:registered.Count -ne 1 -or $script:registered[0] -notmatch 'LeastPrivilege') { throw 'Ignored opt-out' }
''')

    def test_an_empty_root_task_folder_does_not_fail_maintenance(self):
        # GitHub #46: Get-ScheduledTask -TaskPath throws for a folder with no task, as the real cmdlet
        # does, so a PC with nothing in its root task folder failed install maintenance with exit 1.
        self.run_probe(r'''
$script:registered = @()
function Get-BeamerAdministratorPreference($UserSid) { return $true }
function Get-ScheduledTask { param($TaskPath, $ErrorAction)
    if ($TaskPath) { throw "No MSFT_ScheduledTask objects found with property 'TaskPath' equal to '$TaskPath'." }
    return @([pscustomobject]@{ TaskName='OneDrive Reporting Task'; TaskPath='\Microsoft\' })
}
function Register-ScheduledTask { param($TaskName, $TaskPath, $Xml, [switch]$Force, $ErrorAction)
    $script:registered += $Xml
}
Update-BeamerAutostart -ExePath 'C:\Beamer\Beamer.exe' -UserSid 'S-1-5-21-123'
if ($script:registered.Count) { throw 'A task outside the root folder was rewritten' }
''')

    def test_upgrade_preserves_omitted_default_runlevel_without_registration(self):
        self.run_probe(r'''
$script:registered = @()
function Get-BeamerAdministratorPreference($UserSid) { return $false }
function Resolve-BeamerUserSid($Identity) { return $Identity }
function Get-ScheduledTask { param($TaskPath, $ErrorAction)
    return @([pscustomobject]@{ TaskName='Beamer-owner'; TaskPath='\' })
}
function Export-ScheduledTask { param($TaskName, $TaskPath, $ErrorAction)
    return '<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task"><Principals><Principal><UserId>S-1-5-21-123</UserId><LogonType>InteractiveToken</LogonType></Principal></Principals><Actions><Exec><Command>C:\Beamer\Beamer.exe</Command></Exec></Actions></Task>'
}
function Register-ScheduledTask { param($TaskName, $TaskPath, $Xml, [switch]$Force, $ErrorAction)
    $script:registered += $Xml
}
Update-BeamerAutostart -ExePath 'C:\Beamer\Beamer.exe' -UserSid 'S-1-5-21-123'
if ($script:registered.Count) { throw 'Upgrade rewrote the existing default-privilege task' }
''')

    def test_upgrade_materialises_omitted_runlevel_only_for_administrator_preference(self):
        self.run_probe(r'''
$script:registered = @()
$script:original = '<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task"><Triggers><LogonTrigger><Enabled>false</Enabled></LogonTrigger></Triggers><Principals><Principal id="Author"><UserId>S-1-5-21-123</UserId><LogonType>InteractiveToken</LogonType></Principal></Principals><Settings><Enabled>false</Enabled></Settings><Actions Context="Author"><Exec><Command>C:\Beamer\Beamer.exe</Command><Arguments>--hidden --keep-this</Arguments></Exec></Actions></Task>'
function Get-BeamerAdministratorPreference($UserSid) { return $true }
function Resolve-BeamerUserSid($Identity) { return $Identity }
function Get-ScheduledTask { param($TaskPath, $ErrorAction)
    return @([pscustomobject]@{ TaskName='Beamer-owner'; TaskPath='\' })
}
function Export-ScheduledTask { param($TaskName, $TaskPath, $ErrorAction) return $script:original }
function Register-ScheduledTask { param($TaskName, $TaskPath, $Xml, [switch]$Force, $ErrorAction)
    $script:registered += $Xml
}
Update-BeamerAutostart -ExePath 'C:\Beamer\Beamer.exe' -UserSid 'S-1-5-21-123'
if ($script:registered.Count -ne 1) { throw 'Expected exactly one administrator task update' }
[xml]$actual = $script:registered[0]
$ns = New-Object Xml.XmlNamespaceManager($actual.NameTable)
$ns.AddNamespace('t', 'http://schemas.microsoft.com/windows/2004/02/mit/task')
$runLevel = $actual.SelectSingleNode('/t:Task/t:Principals/t:Principal/t:RunLevel', $ns)
if ($null -eq $runLevel -or $runLevel.InnerText -ne 'HighestAvailable') { throw 'Upgrade did not add the namespaced administrator run level' }
[void]$runLevel.ParentNode.RemoveChild($runLevel)
[xml]$wanted = $script:original
if ($actual.OuterXml -ne $wanted.OuterXml) { throw 'Upgrade changed existing task choices' }
''')

    def test_gameinput_recovery_registers_only_fixed_system_action_and_run_permissions(self):
        self.run_probe(r'''
$script:registrations = @()
$script:action = [pscustomobject]@{ Path=''; Arguments=''; WorkingDirectory='' }
$actions = [pscustomobject]@{ Count=0 }
$actions | Add-Member ScriptMethod Create {
    param($type)
    if ($type -ne 0) { throw 'Recovery must use one executable action' }
    $this.Count++
    return $script:action
}
$script:definition = [pscustomobject]@{
    RegistrationInfo=[pscustomobject]@{ Description='' }
    Principal=[pscustomobject]@{ UserId=''; LogonType=0; RunLevel=0 }
    Settings=[pscustomobject]@{ Enabled=$false; AllowDemandStart=$false; DisallowStartIfOnBatteries=$true; StopIfGoingOnBatteries=$true; ExecutionTimeLimit=''; MultipleInstances=0 }
    Triggers=[pscustomobject]@{ Count=0 }
    Actions=$actions
}
$script:folder = [pscustomobject]@{}
$script:folder | Add-Member ScriptMethod RegisterTaskDefinition {
    param($name, $definition, $flags, $userId, $password, $logonType, $sddl)
    $script:registrations += [pscustomobject]@{ Name=$name; Definition=$definition; Flags=$flags; UserId=$userId; Password=$password; LogonType=$logonType; Sddl=$sddl }
}
$script:scheduler = [pscustomobject]@{}
$script:scheduler | Add-Member ScriptMethod Connect {}
$script:scheduler | Add-Member ScriptMethod GetFolder {
    param($path)
    if ($path -ne '\') { throw 'Recovery task escaped the root folder' }
    return $script:folder
}
$script:scheduler | Add-Member ScriptMethod NewTask {
    param($flags)
    if ($flags -ne 0) { throw 'Unexpected task definition flags' }
    return $script:definition
}
function New-Object { param($ComObject)
    if ($ComObject -ne 'Schedule.Service') { throw 'Unexpected COM server' }
    return $script:scheduler
}
Update-BeamerGameInputRecovery
if ($script:registrations.Count -ne 1) { throw 'Expected exactly one task registration' }
$registration = $script:registrations[0]
if ($registration.Name -ne 'Beamer-GameInputRecovery') { throw 'Recovery task name is not fixed' }
if ($registration.UserId -ne 'S-1-5-18' -or $registration.Password -or $registration.LogonType -ne 5) { throw 'Recovery must run as SYSTEM without a password' }
if ($script:definition.Principal.UserId -ne 'S-1-5-18' -or $script:definition.Principal.LogonType -ne 5) { throw 'Task principal disagrees with registration' }
if (($registration.Flags -band 6) -ne 6) { throw 'Reinstall must replace the task definition' }
if ($script:definition.Triggers.Count -ne 0 -or -not $script:definition.Settings.AllowDemandStart -or -not $script:definition.Settings.Enabled) { throw 'Recovery must be enabled and on demand only' }
if ($script:definition.Settings.DisallowStartIfOnBatteries -or $script:definition.Settings.StopIfGoingOnBatteries) { throw 'Recovery must work on battery power' }
if ($script:definition.Settings.MultipleInstances -ne 2 -or $script:definition.Settings.ExecutionTimeLimit -ne 'PT30S') { throw 'Recovery must not queue or run indefinitely' }
if ($actions.Count -ne 1) { throw 'Expected exactly one action' }
$windows = [Environment]::GetFolderPath([Environment+SpecialFolder]::Windows)
if ($script:action.Path -cne (Join-Path $windows 'System32\WindowsPowerShell\v1.0\powershell.exe')) { throw 'Privileged action must use the absolute Windows PowerShell path' }
if ($script:action.Arguments -cne '-NoLogo -NoProfile -NonInteractive -Command "Restart-Service -Name ''GameInputSvc'' -ErrorAction Stop"') { throw 'Recovery action accepts something other than the constant service restart' }
if ($script:action.WorkingDirectory -cne (Join-Path $windows 'System32')) { throw 'Recovery uses a user-writable working directory' }
$sd = [Security.AccessControl.RawSecurityDescriptor]::new($registration.Sddl)
if ($sd.Owner.Value -ne 'S-1-5-32-544' -or $sd.Group.Value -ne 'S-1-5-18') { throw 'Interactive user can own or change the task' }
if (-not ($sd.ControlFlags -band [Security.AccessControl.ControlFlags]::DiscretionaryAclProtected)) { throw 'Task permissions can inherit write access' }
if ($sd.DiscretionaryAcl.Count -ne 3) { throw 'Unexpected task permission grants' }
$expected = @{ 'S-1-5-18'=268435456; 'S-1-5-32-544'=268435456; 'S-1-5-4'=-1610612736 }
foreach ($ace in $sd.DiscretionaryAcl) {
    $sid = $ace.SecurityIdentifier.Value
    if (-not $expected.ContainsKey($sid) -or $ace.AccessMask -ne $expected[$sid] -or $ace.AceQualifier -ne [Security.AccessControl.AceQualifier]::AccessAllowed) { throw 'Task permissions allow changing or deleting the privileged action' }
    $expected.Remove($sid)
}
if ($expected.Count) { throw 'Missing recovery task permissions' }
''')

    def test_gameinput_recovery_uninstall_removes_only_fixed_task_and_is_idempotent(self):
        self.run_probe(r'''
$script:removed = @()
$script:present = $true
function New-Object { throw 'Uninstall must not create a task definition' }
function Get-ScheduledTask { param($TaskName, $TaskPath, $ErrorAction)
    if ($TaskName -ne 'Beamer-GameInputRecovery' -or $TaskPath -ne '\') { throw 'Uninstall queried unrelated tasks' }
    if ($script:present) { return [pscustomobject]@{ TaskName=$TaskName; TaskPath=$TaskPath } }
}
function Unregister-ScheduledTask { param($TaskName, $TaskPath, $Confirm, $ErrorAction)
    $script:removed += [pscustomobject]@{ Name=$TaskName; Path=$TaskPath }
    $script:present = $false
}
Update-BeamerGameInputRecovery -Remove
Update-BeamerGameInputRecovery -Remove
if ($script:removed.Count -ne 1 -or $script:removed[0].Name -ne 'Beamer-GameInputRecovery' -or $script:removed[0].Path -ne '\') { throw 'Uninstall removed another task or failed when already absent' }
''')

    def test_migration_preserves_choices_and_ignores_other_users_and_actions(self):
        self.run_probe(r'''
$script:registered = @()
$script:fixtures = @{}
function Resolve-BeamerUserSid($Identity) { return $Identity }
function Get-ScheduledTask { param($TaskPath, $ErrorAction)
    return @($script:fixtures.Keys | ForEach-Object { [pscustomobject]@{ TaskName = $_; TaskPath = '\' } })
}
function Export-ScheduledTask { param($TaskName, $TaskPath, $ErrorAction) return $script:fixtures[$TaskName] }
function Register-ScheduledTask { param($TaskName, $TaskPath, $Xml, [switch]$Force, $ErrorAction)
    $script:registered += [pscustomobject]@{ Name = $TaskName; Xml = $Xml }
}
$template = '<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task"><Triggers><LogonTrigger><Enabled>false</Enabled><UserId>S-1-5-21-123</UserId></LogonTrigger></Triggers><Principals><Principal id="Author"><UserId>{0}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>HighestAvailable</RunLevel></Principal></Principals><Settings><Enabled>false</Enabled><ExecutionTimeLimit>PT0S</ExecutionTimeLimit></Settings><Actions Context="Author"><Exec><Command>{1}</Command><Arguments>--hidden --keep-this</Arguments><WorkingDirectory>C:\A &amp; B</WorkingDirectory></Exec>{2}</Actions></Task>'
$script:fixtures['Beamer'] = $template -f 'S-1-5-21-123', 'C:\A &amp; B\Beamer.exe', ''
$script:fixtures['Beamer-other-user'] = $template -f 'S-1-5-21-999', 'C:\A &amp; B\Beamer.exe', ''
$script:fixtures['Beamer-other-exe'] = $template -f 'S-1-5-21-123', 'C:\Other\Beamer.exe', ''
$script:fixtures['Beamer-extra-action'] = $template -f 'S-1-5-21-123', 'C:\A &amp; B\Beamer.exe', '<Exec><Command>C:\Other.exe</Command></Exec>'
$script:fixtures['Unrelated'] = $script:fixtures['Beamer']
Update-BeamerAutostart -ExePath 'C:\A & B\Beamer.exe' -UserSid 'S-1-5-21-123'
if ($script:registered.Count -ne 1 -or $script:registered[0].Name -ne 'Beamer') { throw 'Changed an unrelated task or missed the matching task' }
$expected = $script:fixtures['Beamer'].Replace('HighestAvailable', 'LeastPrivilege')
[xml]$actual = $script:registered[0].Xml
[xml]$wanted = $expected
if ($actual.OuterXml -ne $wanted.OuterXml) { throw 'Migration changed existing user choices' }
$script:registered = @()
$script:fixtures = @{}
Update-BeamerAutostart -ExePath 'C:\A & B\Beamer.exe' -UserSid 'S-1-5-21-123'
if ($script:registered.Count) { throw 'Created startup when no task exists' }
''')

    def test_firewall_is_fixed_scope_and_service_recovery_is_optional(self):
        self.run_probe(r'''
$script:rules = @()
$script:restarted = @()
function Get-NetFirewallRule { param($DisplayName, $ErrorAction) return @() }
function Remove-NetFirewallRule { param([Parameter(ValueFromPipeline=$true)]$InputObject) }
function New-NetFirewallRule { param($DisplayName, $Direction, $Protocol, $LocalPort, $Action, $Profile, $LocalAddress, $RemoteAddress, $Program, $ErrorAction)
    $script:rules += [pscustomobject]@{ Name=$DisplayName; Port=$LocalPort; Protocol=$Protocol; Profile=$Profile; Program=$Program; Local=$LocalAddress; Remote=$RemoteAddress; Direction=$Direction; Action=$Action }
}
function Get-Service { param($Name, $ErrorAction) return $null }
function Restart-Service { param($Name, [switch]$Force, $ErrorAction) $script:restarted += $Name }
Repair-BeamerFirewall -ExePath 'C:\A & B\Beamer.exe'
Repair-BeamerGameInput
if ($script:rules.Count -ne 6) { throw 'Expected exactly six firewall rules' }
if (@($script:rules | Where-Object { $_.Program -ne 'C:\A & B\Beamer.exe' -or $_.Direction -ne 'Inbound' -or $_.Action -ne 'Allow' }).Count) { throw 'Rule program or direction broadened' }
$private = @($script:rules | Where-Object { $_.Profile -eq 'Private' })
$public = @($script:rules | Where-Object { $_.Profile -eq 'Public' })
if ($private.Count -ne 3 -or $public.Count -ne 3) { throw 'Rule scope broadened' }
if (@($private | Where-Object { $_.Local -or $_.Remote }).Count) { throw 'Private rules gained an address scope' }
if (@($public | Where-Object { $_.Local -ne '192.168.137.1' -or $_.Remote -ne '192.168.137.0/24' }).Count) { throw 'A Public rule is not limited to the hotspot address' }
if (($private | ForEach-Object { "$($_.Protocol):$($_.Port)" }) -join ',' -ne 'TCP:24820,UDP:24821,TCP:24821') { throw 'Unexpected ports or protocols' }
if (($public | ForEach-Object { "$($_.Protocol):$($_.Port)" }) -join ',' -ne 'TCP:24820,UDP:24821,TCP:24821') { throw 'Unexpected hotspot ports or protocols' }
if ($script:restarted.Count) { throw 'Restarted absent GameInput service' }
function Get-Service { param($Name, $ErrorAction) return [pscustomobject]@{ Name='GameInputSvc' } }
Repair-BeamerGameInput
if ($script:restarted.Count -ne 1 -or $script:restarted[0] -ne 'GameInputSvc') { throw 'Did not recover only GameInputSvc' }
''')

    def test_uninstall_never_treats_a_task_name_as_a_pattern(self):
        self.run_probe(r'''
$script:tasks = @([pscustomobject]@{ TaskName='Beamer-[p]c'; TaskPath='\'; User='S-1-5-21-123' },
    [pscustomobject]@{ TaskName='Beamer-pc'; TaskPath='\'; User='S-1-5-21-456' })
function Resolve-BeamerUserSid($Identity) { return $Identity }
function Get-ScheduledTask { param($TaskPath, $ErrorAction) return $script:tasks }
function Export-ScheduledTask { param($TaskName, $TaskPath, $ErrorAction)
    $user = @($script:tasks | Where-Object { $_.TaskName -ceq $TaskName })[0].User
    return '<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task"><Principals><Principal><UserId>' + $user + '</UserId><LogonType>InteractiveToken</LogonType></Principal></Principals><Actions><Exec><Command>C:\Beamer\Beamer.exe</Command></Exec></Actions></Task>'
}
function Unregister-ScheduledTask { param($TaskName, $TaskPath, $InputObject, $Confirm, $ErrorAction)
    $script:tasks = @($script:tasks | Where-Object { if ($InputObject) { $_ -ne $InputObject } else { $_.TaskName -notlike $TaskName } })
}
Update-BeamerAutostart -ExePath 'C:\Beamer\Beamer.exe' -UserSid 'S-1-5-21-123' -Remove
if ((@($script:tasks).TaskName -join ',') -cne 'Beamer-pc') { throw "Left: $(@($script:tasks).TaskName -join ',')" }
''')

    def test_uninstall_removes_only_matching_tasks_and_program_rules(self):
        self.run_probe(r'''
$script:removedTasks = @()
$script:removedRules = @()
function Resolve-BeamerUserSid($Identity) { return $Identity }
function Get-ScheduledTask { param($TaskPath, $ErrorAction) return [pscustomobject]@{ TaskName='Beamer'; TaskPath='\' } }
function Export-ScheduledTask { param($TaskName, $TaskPath, $ErrorAction)
    return '<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task"><Principals><Principal><UserId>S-1-5-21-123</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals><Actions><Exec><Command>C:\Beamer\Beamer.exe</Command></Exec></Actions></Task>'
}
function Unregister-ScheduledTask { param($InputObject, $Confirm, $ErrorAction) $script:removedTasks += $InputObject.TaskName }
$script:names = @('Beamer Receiver (TCP-In)', 'Beamer Pairing (UDP-In)', 'Beamer Pairing (TCP-In)',
    'Beamer Receiver Hotspot (TCP-In)', 'Beamer Pairing Hotspot (UDP-In)', 'Beamer Pairing Hotspot (TCP-In)')
function Get-NetFirewallRule { param($DisplayName, $ErrorAction)
    if ($script:names -notcontains $DisplayName) { return @() }
    return @([pscustomobject]@{ Name="ours:$DisplayName" }, [pscustomobject]@{ Name="other-install:$DisplayName" })
}
function Get-NetFirewallApplicationFilter { param([Parameter(ValueFromPipeline=$true)]$InputObject)
    process { if ($InputObject.Name -like 'ours:*') { [pscustomobject]@{ Program='C:\Beamer\Beamer.exe' } } else { [pscustomobject]@{ Program='C:\Other\Beamer.exe' } } }
}
function Remove-NetFirewallRule { param([Parameter(ValueFromPipeline=$true)]$InputObject) process { $script:removedRules += $InputObject.Name } }
Update-BeamerAutostart -ExePath 'C:\Beamer\Beamer.exe' -UserSid 'S-1-5-21-123' -Remove
Remove-BeamerFirewall -ExePath 'C:\Beamer\Beamer.exe'
if ($script:removedTasks.Count -ne 1 -or $script:removedTasks[0] -ne 'Beamer') { throw 'Matching task was not removed' }
if (@($script:removedRules | Where-Object { $_ -notlike 'ours:*' }).Count) { throw 'Removed another install firewall rule' }
if ((@($script:removedRules | ForEach-Object { $_.Substring(5) } | Sort-Object) -join '|') -ne ((@($script:names) | Sort-Object) -join '|')) { throw 'Did not remove each of the six rules once' }
''')


@unittest.skipUnless(os.name == "nt", "Launcher handoff is checked on Windows")
class LauncherArgumentHandoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.powershell = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) /
                             "System32/WindowsPowerShell/v1.0/powershell.exe")
        probe = r'''
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
[pscustomobject]@{
    elevated = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    session = (Get-Process -Id $PID).SessionId
    sid = $identity.User.Value
} | ConvertTo-Json -Compress
'''
        result = subprocess.run(
            [cls.powershell, "-NoProfile", "-NonInteractive", "-Command", probe],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode:
            raise unittest.SkipTest("Could not establish a safe noninteractive launcher context")
        context = json.loads(result.stdout)
        if not context["elevated"] or context["session"] != 0:
            raise unittest.SkipTest("Real launcher handoff requires an elevated process in session 0")
        cls.caller_sid = context["sid"]

    def prepare_launcher(self, directory):
        root = Path(directory)
        launcher = root / "Invoke-InstallMaintenance.ps1"
        shutil.copyfile(WIN_APP / launcher.name, launcher)
        (root / "Install-Maintenance.ps1").write_text(r'''
[CmdletBinding()]
param([string]$ExePath, [string]$UserSid, [switch]$Remove)
$ErrorActionPreference = 'Stop'
[pscustomobject]@{ ExePath=$ExePath; UserSid=$UserSid; Remove=[bool]$Remove } |
    ConvertTo-Json -Compress | Set-Content -LiteralPath (Join-Path $PSScriptRoot 'received.json') -Encoding UTF8
''', encoding="utf-8-sig")
        return launcher

    def run_file(self, script, *arguments):
        return subprocess.run(
            [self.powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(script), *arguments],
            capture_output=True, text=True, timeout=30,
        )

    def test_file_handoff_keeps_metacharacters_sid_and_remove_literal(self):
        with tempfile.TemporaryDirectory(prefix="ADMIN2 launcher ' & $(1+1) ; ", dir=WIN_APP.parent) as directory:
            launcher = self.prepare_launcher(directory)
            exe = str(Path(directory) / "Receiver ' & $(2+2) ; literal" / "Beamer.exe")
            for remove in (False, True):
                with self.subTest(remove=remove):
                    result = self.run_file(launcher, "-ExePath", exe, *(["-Remove"] if remove else []))
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    received = json.loads((Path(directory) / "received.json").read_text(encoding="utf-8-sig"))
                    self.assertEqual(received, {"ExePath": exe, "UserSid": self.caller_sid, "Remove": remove})

    def test_quote_bearing_exe_path_is_rejected_before_child_launch(self):
        with tempfile.TemporaryDirectory(prefix="ADMIN2 invalid argument ", dir=WIN_APP.parent) as directory:
            self.prepare_launcher(directory)
            driver = Path(directory) / "invoke-invalid.ps1"
            driver.write_text(r'''
$ErrorActionPreference = 'Stop'
$badPath = $PSScriptRoot + '\bad"argument\Beamer.exe'
& (Join-Path $PSScriptRoot 'Invoke-InstallMaintenance.ps1') -ExePath $badPath
exit $LASTEXITCODE
''', encoding="utf-8-sig")
            result = self.run_file(driver)
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("Invalid installer path", " ".join((result.stdout + result.stderr).split()))
            self.assertFalse((Path(directory) / "received.json").exists(), "The maintenance child ran before path validation")


@unittest.skipUnless(os.name == "nt", "Maintenance failures are checked on Windows")
class MaintenanceFailureTests(unittest.TestCase):
    def run_script(self, script):
        return subprocess.run(
            [shutil.which("powershell") or "pwsh", "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-File", str(script)],
            capture_output=True, text=True, errors="replace", timeout=30,
        )

    def test_child_logs_the_real_error_and_failing_step(self):
        with tempfile.TemporaryDirectory(prefix="beamer-maintenance-error-") as directory:
            root = Path(directory)
            maintenance = root / MAINTENANCE.name
            shutil.copyfile(MAINTENANCE, maintenance)
            (root / "Beamer.exe").touch()
            driver = root / "probe.ps1"
            driver.write_text(r'''
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Install-Maintenance.ps1')
function New-Object { return [pscustomobject]@{} | Add-Member ScriptMethod IsInRole { param($role) return $true } -PassThru }
function Assert-BeamerTargetExe {}
function Update-BeamerAutostart { throw 'Synthetic task failure 0xD000005A: accès refusé' }
function Repair-BeamerFirewall { throw 'Firewall must not run after the first failure' }
function Update-BeamerGameInputRecovery { throw 'Recovery must not run after the first failure' }
function Repair-BeamerGameInput { throw 'Service repair must not run after the first failure' }
function Remove-BeamerFirewall { throw 'Firewall removal must not run after the first failure' }
$ExePath = Join-Path $PSScriptRoot 'Beamer.exe'
$UserSid = "USERSID"
$ast = [Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot 'Install-Maintenance.ps1'), [ref]$null, [ref]$null)
# Keep file invocation semantics ($PSScriptRoot) after replacing the maintenance mutations.
$entry = Join-Path $PSScriptRoot 'entry.ps1'
$ast.EndBlock.Statements[-1].Extent.Text | Set-Content -LiteralPath $entry -Encoding UTF8
& $entry
exit $LASTEXITCODE
''', encoding="utf-8-sig")
            source = driver.read_text(encoding="utf-8-sig")
            for user, logged in (("$([Security.Principal.WindowsIdentity]::GetCurrent().User.Value)", True),
                                 ("S-1-5-18", False)):
                with self.subTest(logged=logged):
                    log = root / "install-maintenance.log"
                    log.unlink(missing_ok=True)
                    driver.write_text(source.replace("USERSID", user), encoding="utf-8-sig")
                    result = self.run_script(driver)
                    output = (result.stdout or "") + (result.stderr or "")
                    self.assertEqual(result.returncode, 1, output)
                    self.assertIn("Synthetic task failure 0xD000005A", output)
                    self.assertEqual(log.is_file(), logged, output)
                    if logged:
                        detail = log.read_text(encoding="utf-8-sig")
                        self.assertIn("Synthetic task failure 0xD000005A: accès refusé", detail)
                        self.assertIn("Update-BeamerAutostart", detail)

    def test_a_missing_beamer_stops_an_install_but_not_a_removal(self):
        with tempfile.TemporaryDirectory(prefix="beamer-maintenance-missing-") as directory:
            root = Path(directory)
            shutil.copyfile(MAINTENANCE, root / MAINTENANCE.name)
            driver = root / "probe.ps1"
            for remove, expected in (("$true", 0), ("$false", 1)):
                with self.subTest(remove=remove):
                    done = root / "done.txt"
                    done.unlink(missing_ok=True)
                    driver.write_text(r'''
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Install-Maintenance.ps1')
function New-Object { return [pscustomobject]@{} | Add-Member ScriptMethod IsInRole { param($role) return $true } -PassThru }
function Get-BeamerProfileImagePath([string]$UserSid) { return $PSScriptRoot }
function Step($Name) { Add-Content -LiteralPath (Join-Path $PSScriptRoot 'done.txt') -Value $Name }
function Remove-BeamerSecureDesktop { Step 'secure' }
function Update-BeamerAutostart { Step 'tasks' }
function Remove-BeamerLegacyMachineEntries { Step 'entries' }
function Remove-BeamerFirewall { Step 'rules' }
function Remove-BeamerSharedComponents { Step 'shared' }
function Clear-BeamerUnpackedCopies { return 0 }
function Remove-BeamerProtectedMaintenanceCopy { Step 'copy' }
function Repair-BeamerFirewall { Step 'repair' }
function Update-BeamerGameInputRecovery { Step 'repair' }
function Repair-BeamerGameInput { Step 'repair' }
$ExePath = Join-Path $PSScriptRoot 'app\Beamer.exe'
$UserSid = 'S-1-5-18'
[switch]$Remove = REMOVE
$ast = [Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot 'Install-Maintenance.ps1'), [ref]$null, [ref]$null)
$entry = Join-Path $PSScriptRoot 'entry.ps1'
$ast.EndBlock.Statements[-1].Extent.Text | Set-Content -LiteralPath $entry -Encoding UTF8
& $entry
exit $LASTEXITCODE
'''.replace("REMOVE", remove), encoding="utf-8-sig")
                    result = self.run_script(driver)
                    self.assertEqual(result.returncode, expected, (result.stdout or "") + (result.stderr or ""))
                    self.assertEqual(done.read_text().split() if done.is_file() else [],
                                     ["secure", "tasks", "entries", "rules", "shared", "copy"] if expected == 0 else [])

    def test_launcher_distinguishes_cancel_failure_and_success_without_uac(self):
        for outcome, expected in (("cancel", 1223), ("wrapped-cancel", 1223), ("failure", 1), ("success", 0), ("launch-error", 1)):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory(prefix="beamer-launcher-error-") as directory:
                root = Path(directory)
                shutil.copyfile(WIN_APP / "Invoke-InstallMaintenance.ps1", root / "Invoke-InstallMaintenance.ps1")
                log = root / "install-maintenance.log"
                log.write_text("Stale error from an earlier install", encoding="utf-8-sig")
                driver = root / "probe.ps1"
                driver.write_text(r'''
$ErrorActionPreference = 'Stop'
function New-Object { return [pscustomobject]@{} | Add-Member ScriptMethod IsInRole { param($role) return $false } -PassThru }
function Start-Process {
    param($FilePath, $ArgumentList, $Verb, $WindowStyle, [switch]$Wait, [switch]$PassThru)
    if ($Verb -ne 'RunAs' -or $WindowStyle -ne 'Hidden') { throw 'Incorrect elevation handoff' }
    switch ('OUTCOME') {
        'cancel' { throw [ComponentModel.Win32Exception]::new(1223) }
        'wrapped-cancel' { throw [InvalidOperationException]::new('Launch cancelled', [ComponentModel.Win32Exception]::new(1223)) }
        'launch-error' { throw [ComponentModel.Win32Exception]::new(5) }
        'failure' {
            'Synthetic child error 0xD000005A' | Set-Content -LiteralPath (Join-Path $PSScriptRoot 'install-maintenance.log') -Encoding UTF8
            return [pscustomobject]@{ ExitCode=1 }
        }
        'success' { return [pscustomobject]@{ ExitCode=0 } }
    }
}
& (Join-Path $PSScriptRoot 'Invoke-InstallMaintenance.ps1') -ExePath (Join-Path $PSScriptRoot 'Beamer.exe')
exit $LASTEXITCODE
'''.replace("OUTCOME", outcome), encoding="utf-8-sig")
                result = self.run_script(driver)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                detail = log.read_text(encoding="utf-8-sig") if log.exists() else ""
                self.assertNotIn("Stale error", detail)
                if outcome in ("cancel", "wrapped-cancel"):
                    self.assertIn("You cancelled the permission request.", detail)
                    self.assertNotIn("exit code 1", detail)
                elif outcome == "failure":
                    self.assertIn("Synthetic child error 0xD000005A", detail)
                elif outcome == "launch-error":
                    self.assertTrue(detail)
                    self.assertNotIn("cancelled", detail)
                else:
                    self.assertEqual(detail, "")

    def test_powershell_installer_surfaces_failure_detail_and_cancellation(self):
        for code, expected in ((1, "Synthetic maintenance failure"), (1223, "You cancelled the permission request.")):
            with self.subTest(code=code), tempfile.TemporaryDirectory(prefix="beamer-installer-error-") as directory:
                root = Path(directory)
                installer = str(WIN_APP / "Install-Beamer.ps1").replace("'", "''")
                (root / "launcher.ps1").write_text(f"exit {code}\n", encoding="utf-8-sig")
                (root / "install-maintenance.log").write_text("Synthetic maintenance failure", encoding="utf-8-sig")
                driver = root / "probe.ps1"
                driver.write_text(r'''
$ErrorActionPreference = 'Stop'
$ast = [Management.Automation.Language.Parser]::ParseFile('INSTALLER', [ref]$null, [ref]$null)
$statements = $ast.EndBlock.Statements
for ($index = 0; $index -lt $statements.Count; $index++) {
    if ($statements[$index].Extent.Text.StartsWith('& $PowerShellPath ') -and
        $statements[$index].Extent.Text.Contains('-ExePath $ExeDestination')) { break }
}
if ($index -ge $statements.Count) { throw 'Missing installer maintenance handoff' }
# Execute only the real handoff and result handling, excluding builds and installation.
$entry = Join-Path $PSScriptRoot 'handoff.ps1'
$statements[$index..($index + 2)].Extent.Text | Set-Content -LiteralPath $entry -Encoding UTF8
$PowerShellPath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$MaintenanceLauncher = Join-Path $PSScriptRoot 'launcher.ps1'
$ExeDestination = Join-Path $PSScriptRoot 'Beamer.exe'
& $entry
'''.replace("INSTALLER", installer), encoding="utf-8-sig")
                result = self.run_script(driver)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(expected, " ".join((result.stdout + result.stderr).split()))


if __name__ == "__main__":
    unittest.main()
