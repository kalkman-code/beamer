import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


WIN_APP = Path(__file__).resolve().parents[1]
SETUP = (WIN_APP / "Beamer-Setup.iss").read_text(encoding="utf-8")
LAUNCHER = WIN_APP / "Invoke-InstallMaintenance.ps1"
MAINTENANCE = WIN_APP / "Install-Maintenance.ps1"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh") or ""

USER = "S-1-5-21-1000-2000-3000-1001"
ADMIN = "S-1-5-21-1000-2000-3000-500"
OTHER = "S-1-5-21-1000-2000-3000-1002"


def section(name):
    start = SETUP.index(name)
    following = re.search(r"(?m)^\[[A-Za-z]+\]\s*$", SETUP[start + len(name):])
    return SETUP[start:start + len(name) + following.start()] if following else SETUP[start:]


def code_function(name):
    start = SETUP.index(name, SETUP.index("[Code]"))
    end = re.search(r"(?m)^(?:function|procedure) ", SETUP[start + len(name):])
    return SETUP[start:start + len(name) + end.start()] if end else SETUP[start:]


def run_powershell(script, body):
    path = str(script).replace("'", "''")
    source = f"$ErrorActionPreference = 'Stop'\n. '{path}'\n" + body
    with tempfile.TemporaryDirectory(prefix="beamer-gh100-") as directory:
        probe = Path(directory) / "probe.ps1"
        probe.write_text(source, encoding="utf-8-sig")
        return subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                               "-File", str(probe)], capture_output=True, text=True, timeout=60)


@unittest.skipUnless(POWERSHELL, "PowerShell is required")
class SignedInUserDecisionTests(unittest.TestCase):

    CASES = [
        ("same-user admin, elevated at its own desktop", USER, "", True, True, False, [USER], None),
        ("same-user admin, elevated over SSH with no desktop", USER, "", True, True, False, [], None),
        ("same-user admin, not yet elevated", USER, "", False, True, False, [USER], None),
        ("Run as different user with a second administrator account", ADMIN, "", False, True, False, [USER], "other-account"),
        ("Run as administrator with another account's credentials", ADMIN, "", True, True, False, [USER], "other-account"),
        ("elevated beside an unreadable desktop owner", ADMIN, "", True, True, False, [None], "other-account"),
        ("standard user at their own desktop", USER, "", False, False, False, [USER], None),
        ("standard user with no desktop", USER, "", False, False, False, [], "no-desktop"),
        ("standard user in Remote Desktop", USER, "", False, False, True, [USER], "remote"),
        ("standard user beside a second account's explorer", USER, "", False, False, False, [USER, None], "several"),
        ("administrator pass for the signed-in standard user", ADMIN, USER, True, True, False, [USER], None),
        ("administrator pass for the signed-in user, two explorer windows", ADMIN, USER, True, True, False, [USER, USER], None),
        ("administrator pass named someone not signed in here", ADMIN, OTHER, True, True, False, [USER], "other-account"),
        ("administrator pass with two desktop owners", ADMIN, USER, True, True, False, [USER, OTHER], "several"),
        ("administrator pass with an unreadable owner", ADMIN, USER, True, True, False, [USER, None], "several"),
        ("administrator pass with no desktop", ADMIN, USER, True, True, False, [], "no-desktop"),
        ("administrator pass in Remote Desktop", ADMIN, USER, True, True, True, [USER], "remote"),
        ("same-user administrator pass", USER, USER, True, True, False, [USER], None),
        ("same-user administrator pass over SSH", USER, USER, True, True, False, [], None),
    ]

    def test_every_case_is_decided_as_specified(self):
        rows = []
        for name, self_sid, target, elevated, can_elevate, remote, owners, _ in self.CASES:
            owner_list = ", ".join("$null" if owner is None else f"'{owner}'" for owner in owners)
            label = name.replace("'", "''")
            rows.append(
                f"$r = Get-BeamerIdentityProblem -SelfSid '{self_sid}' -TargetSid '{target}' "
                f"-Elevated ${str(elevated).lower()} -CanElevateAsSelf ${str(can_elevate).lower()} "
                f"-Remote ${str(remote).lower()} -ExplorerOwners @({owner_list})\n"
                f"$results += ,@('{label}', $(if ($r) {{ $r }} else {{ 'ok' }}))"
            )
        body = "$results = @()\n" + "\n".join(rows) + "\n$results | ForEach-Object { $_ -join '|' }\n"
        result = run_powershell(LAUNCHER, body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        actual = dict(line.split("|", 1) for line in result.stdout.strip().splitlines())
        for name, *_, expected in self.CASES:
            with self.subTest(name):
                self.assertEqual(actual[name], expected or "ok")

    def test_every_refusal_says_what_to_do(self):
        result = run_powershell(LAUNCHER, "$script:BeamerIdentityMessages | ConvertTo-Json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        messages = json.loads(result.stdout)
        self.assertEqual(set(messages), {"other-account", "no-desktop", "several", "remote"})
        self.assertIn('do not choose "Run as administrator"', messages["other-account"])
        self.assertIn("an administrator can type their own name and password", messages["other-account"])
        self.assertIn("Sign in to Windows at this computer", messages["no-desktop"])
        self.assertIn("restart the computer", messages["several"])
        self.assertIn("Run Setup at the computer itself", messages["remote"])
        for reason in ("no-desktop", "several", "remote"):
            self.assertIn("No files were changed.", messages[reason])

    def test_check_refuses_with_the_message_and_never_with_another_sid(self):
        body = r'''
function Get-BeamerIdentityFacts {
    [pscustomobject]@{ SelfSid = 'ADMIN'; Elevated = $true; CanElevateAsSelf = $true; Remote = $false; ExplorerOwners = @('USER') }
}
$facts = Assert-BeamerSignedInUser -TargetSid 'USER'
if ($facts.SelfSid -ne 'ADMIN') { throw 'Facts were not returned' }
$refused = $null
try { Assert-BeamerSignedInUser -TargetSid 'OTHER' | Out-Null } catch [InvalidOperationException] { $refused = $_.Exception.Message }
if ($refused -notmatch 'different Windows account') { throw "Accepted another account: $refused" }
$refused = $null
try { Assert-BeamerSignedInUser -TargetSid 'not-a-sid' | Out-Null } catch { $refused = $_ }
if (-not $refused) { throw 'Accepted a malformed SID' }
'''.replace("ADMIN", ADMIN).replace("OTHER", OTHER).replace("USER", USER)
        result = run_powershell(LAUNCHER, body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


@unittest.skipUnless(POWERSHELL, "PowerShell is required")
class LegacyMachineEntryTests(unittest.TestCase):

    def run_cleanup(self, registered, shortcut_target):
        body = r'''
$script:removedViews = @()
$script:removedFiles = @()
$script:registered = @{ Registry64 = REGISTERED; Registry32 = $null }
function Get-BeamerMachineRegistration([string]$View) { return $script:registered[$View] }
function Remove-BeamerMachineRegistration([string]$View) { $script:removedViews += $View }
function Get-BeamerShortcutTarget([string]$Path) { return TARGET }
function Get-BeamerCommonShortcutPath { return 'C:\ProgramData\Microsoft\Windows\Start Menu\Programs\Beamer.lnk' }
function Test-Path { param($LiteralPath, $PathType) return $LiteralPath -like '*Beamer.lnk' }
function Remove-Item { param($LiteralPath, [switch]$Force) $script:removedFiles += $LiteralPath }
Remove-BeamerLegacyMachineEntries -ExePath 'C:\Users\alex\AppData\Local\Beamer\Beamer.exe'
[pscustomobject]@{ views = @($script:removedViews); files = @($script:removedFiles) } | ConvertTo-Json -Compress
'''.replace("REGISTERED", registered).replace("TARGET", shortcut_target)
        result = run_powershell(MAINTENANCE, body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_this_users_legacy_entries_are_removed(self):
        removed = self.run_cleanup("'C:\\Users\\ALEX\\AppData\\Local\\Beamer\\'",
                                   "'C:\\Users\\alex\\AppData\\Local\\Beamer\\Beamer.exe'")
        self.assertEqual(removed["views"], ["Registry64"])
        self.assertEqual(len(removed["files"]), 1)
        self.assertTrue(removed["files"][0].endswith("Beamer.lnk"))

    def test_another_accounts_legacy_entries_are_kept(self):
        removed = self.run_cleanup("'C:\\Users\\admin\\AppData\\Local\\Beamer'",
                                   "'C:\\Users\\admin\\AppData\\Local\\Beamer\\Beamer.exe'")
        self.assertEqual(removed["views"], [])
        self.assertEqual(removed["files"], [])

    def test_maintenance_runs_cleanup_for_install_and_uninstall(self):
        source = MAINTENANCE.read_text(encoding="utf-8")
        entry = source[source.index("if ($MyInvocation.InvocationName -ne '.') {"):]
        self.assertLess(entry.index("Remove-BeamerLegacyMachineEntries -ExePath $ExePath"), entry.index("if ($Remove) {"))
        cleanup = source[source.index("function Get-BeamerMachineRegistration"):source.index("if ($MyInvocation.InvocationName")]
        self.assertIn("CommonPrograms", cleanup)
        self.assertNotIn("LocalApplicationData", cleanup)
        self.assertNotIn("UserProfile", cleanup)

    def test_elevated_failure_log_is_written_only_for_the_same_account(self):
        source = MAINTENANCE.read_text(encoding="utf-8")
        entry = source[source.index("if ($MyInvocation.InvocationName -ne '.') {"):]
        handler = entry[entry.index("$failure = $_"):]
        self.assertLess(handler.index("$sameAccount"), handler.index("Set-Content"))
        self.assertIn("if ($sameAccount) {", handler)

    @unittest.skipUnless(os.name == "nt", "Windows path rules require Windows")
    def test_target_exe_validation_rejects_cross_account_outside_profile_traversal_and_sid_mismatch(self):
        body = r'''
function Get-BeamerPathOwner([string]$Path) { return $script:owner }
function Get-BeamerProfileImagePath([string]$UserSid) { return 'C:\Users\alice' }
function Get-BeamerUserRegistrations([string]$UserSid) { return @($script:regs) }
$script:owner = 'USER'
$script:regs = @()
Assert-BeamerTargetExe -ExePath 'C:\Users\alice\AppData\Local\Beamer\Beamer.exe' -UserSid 'USER' -SelfSid 'ADMIN' -ScriptRoot 'C:\Temp'
$script:regs = @('C:\Custom\Beamer')
Assert-BeamerTargetExe -ExePath 'C:\Custom\Beamer\Beamer.exe' -UserSid 'USER' -SelfSid 'ADMIN' -ScriptRoot 'C:\Temp'
$script:owner = 'S-1-5-32-544'
$script:regs = @()
Assert-BeamerTargetExe -ExePath 'C:\Users\alice\AppData\Local\Beamer\Beamer.exe' -UserSid 'USER' -SelfSid 'USER' -ScriptRoot 'C:\Temp'
$script:owner = 'OTHER'
Assert-BeamerTargetExe -ExePath 'C:\Users\alice\AppData\Local\Beamer\Beamer.exe' -UserSid 'USER' -SelfSid 'ADMIN' -ScriptRoot 'C:\Temp' -ExeMissing
$cases = @(
    @{ name = 'cross-account-admin-owned'; exe = 'C:\Users\alice\AppData\Local\Beamer\Beamer.exe'; user = 'USER'; self = 'ADMIN'; owner = 'S-1-5-32-544'; regs = @(); root = 'C:\Temp'; expect = 'owned by another account' },
    @{ name = 'other-user-exe'; exe = 'C:\Users\bob\AppData\Local\Beamer\Beamer.exe'; user = 'USER'; self = 'ADMIN'; owner = 'OTHER'; regs = @(); root = 'C:\Temp'; expect = 'owned by another account' },
    @{ name = 'outside-profile-unregistered'; exe = 'C:\Users\bob\AppData\Local\Beamer\Beamer.exe'; user = 'USER'; self = 'ADMIN'; owner = 'USER'; regs = @(); root = 'C:\Temp'; expect = 'outside the user' },
    @{ name = 'traversal'; exe = 'C:\Users\alice\..\bob\Beamer.exe'; user = 'USER'; self = 'ADMIN'; owner = 'USER'; regs = @(); root = 'C:\Temp'; expect = 'installed Beamer.exe path' },
    @{ name = 'unc-path'; exe = '\\server\share\Beamer.exe'; user = 'USER'; self = 'ADMIN'; owner = 'USER'; regs = @(); root = 'C:\Temp'; expect = 'installed Beamer.exe path' },
    @{ name = 'percent-char'; exe = 'C:\Users\alice\%TEMP%\Beamer.exe'; user = 'USER'; self = 'ADMIN'; owner = 'USER'; regs = @(); root = 'C:\Temp'; expect = 'installed Beamer.exe path' },
    @{ name = 'maintenance-sid-mismatch'; exe = 'C:\Users\alice\AppData\Local\Beamer\Beamer.exe'; user = 'USER'; self = 'ADMIN'; owner = 'USER'; regs = @(); root = (Join-Path ([Environment]::GetFolderPath([Environment+SpecialFolder]::ProgramFiles)) 'Beamer\Maintenance\OTHER'); expect = 'does not match the target user' }
)
foreach ($c in $cases) {
    $script:owner = $c.owner
    $script:regs = $c.regs
    $msg = $null
    try {
        Assert-BeamerTargetExe -ExePath $c.exe -UserSid $c.user -SelfSid $c.self -ScriptRoot $c.root
    } catch { $msg = $_.Exception.Message }
    if (-not $msg -or $msg -notlike "*$($c.expect)*") {
        throw "Case $($c.name) failed: got '$msg', expected '*$($c.expect)*'"
    }
}
'''.replace("ADMIN", ADMIN).replace("OTHER", OTHER).replace("USER", USER)
        result = run_powershell(MAINTENANCE, body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(os.name == "nt", "NTFS junctions require Windows")
    def test_junction_in_target_exe_or_legacy_shortcut_is_refused(self):
        with tempfile.TemporaryDirectory(prefix="beamer-junc-") as directory:
            root = Path(directory).resolve()
            real_dir = root / "real"
            real_dir.mkdir()
            (real_dir / "Beamer.exe").write_bytes(b"stub")
            (real_dir / "Beamer.lnk").write_bytes(b"stub")
            link_dir = root / "link"
            mklink = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link_dir), str(real_dir)],
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(mklink.returncode, 0, mklink.stdout + mklink.stderr)
            exe_via_link = str(link_dir / "Beamer.exe").replace("'", "''")
            lnk_via_link = str(link_dir / "Beamer.lnk").replace("'", "''")
            profile = str(root).replace("'", "''")
            body = f'''
function Get-BeamerPathOwner([string]$Path) {{ return '{USER}' }}
function Get-BeamerProfileImagePath([string]$UserSid) {{ return '{profile}' }}
function Get-BeamerUserRegistrations([string]$UserSid) {{ return @() }}
$exeErr = $null
try {{
    Assert-BeamerTargetExe -ExePath '{exe_via_link}' -UserSid '{USER}' -SelfSid '{ADMIN}' -ScriptRoot 'C:\\Temp'
}} catch {{ $exeErr = $_.Exception.Message }}
if ($exeErr -notlike '*redirected*') {{ throw "Accepted junction exe: $exeErr" }}
function Get-BeamerMachineRegistration([string]$View) {{ return $null }}
function Get-BeamerCommonShortcutPath {{ return '{lnk_via_link}' }}
function Get-BeamerShortcutTarget([string]$Path) {{ throw 'Read redirected shortcut' }}
$lnkErr = $null
try {{
    Remove-BeamerLegacyMachineEntries -ExePath '{exe_via_link}'
}} catch {{ $lnkErr = $_.Exception.Message }}
if ($lnkErr -notlike '*redirected*') {{ throw "Accepted junction shortcut: $lnkErr" }}
'''
            result = run_powershell(MAINTENANCE, body)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_all_installer_scripts_reset_psmodulepath_and_set_working_directory(self):
        for name in ("Install-Maintenance.ps1", "Invoke-InstallMaintenance.ps1", "Get-InstallDirectory.ps1"):
            source = (WIN_APP / name).read_text(encoding="utf-8")
            with self.subTest(script=name):
                self.assertIn('$env:PSModulePath = "$PSHOME\\Modules"', source)
        launcher = LAUNCHER.read_text(encoding="utf-8")
        self.assertEqual(launcher.count("-WorkingDirectory $System32"), 2)
        self.assertIn("$System32 = [Environment]::SystemDirectory", launcher)
        self.assertNotIn("$env:SystemRoot", launcher)


@unittest.skipUnless(POWERSHELL, "PowerShell is required")
class SharedComponentTests(unittest.TestCase):
    def shared(self, markers=(), profiles=(), registered=None):
        with tempfile.TemporaryDirectory(prefix="beamer-shared-") as directory:
            base = Path(directory).resolve() / "Maintenance"
            for name, has_script in markers:
                (base / name).mkdir(parents=True)
                if has_script:
                    (base / name / "Install-Maintenance.ps1").write_text("exit 1", encoding="utf-8")
            known = ", ".join(f"'{sid}'" for sid in profiles)
            machine = f"'{registered}'" if registered else "$null"
            body = rf"""
function Get-BeamerMaintenanceBase {{ return '{str(base).replace("'", "''")}' }}
function Get-BeamerProfileImagePath([string]$UserSid) {{ if (@({known}) -contains $UserSid) {{ return 'C:\Users\someone' }} }}
function Get-BeamerMachineRegistration([string]$View) {{ if ($View -eq 'Registry64') {{ return {machine} }} }}
if (Test-BeamerUsedByAnotherAccount -ExePath 'C:\Users\alex\AppData\Local\Beamer\Beamer.exe' -UserSid '{USER}') {{ 'shared' }} else {{ 'alone' }}
"""
            result = run_powershell(MAINTENANCE, body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout.strip().splitlines()[-1]

    def test_only_another_accounts_beamer_counts(self):
        cases = [
            ("nobody", {}, "alone"),
            ("only this account", {"markers": [(USER, True)], "profiles": [USER]}, "alone"),
            ("a second account", {"markers": [(USER, True), (OTHER, True)], "profiles": [USER, OTHER]}, "shared"),
            ("a deleted account", {"markers": [(USER, True), (OTHER, True)], "profiles": [USER]}, "alone"),
            ("a folder without the script", {"markers": [(OTHER, False)], "profiles": [OTHER]}, "alone"),
            ("a folder that is not an account", {"markers": [("Old", True)], "profiles": ["Old"]}, "alone"),
            ("another account's administrator-mode install",
             {"registered": r"C:\Users\sam\AppData\Local\Beamer"}, "shared"),
        ]
        if os.name == "nt":
            cases.append(("this account's administrator-mode install",
                          {"registered": r"C:\Users\ALEX\AppData\Local\Beamer\\"}, "alone"))
        for name, facts, expected in cases:
            with self.subTest(name):
                self.assertEqual(self.shared(**facts), expected)

    def removal(self, shared):
        body = rf"""
$script:calls = @()
function Test-BeamerUsedByAnotherAccount([string]$ExePath, [string]$UserSid) {{ return ${str(shared).lower()} }}
function Update-BeamerGameInputRecovery([switch]$Remove) {{ $script:calls += "gameinput:$Remove" }}
function Remove-BeamerDepartingApprovals([string]$UserSid) {{ $script:calls += "approvals:$UserSid" }}
Remove-BeamerSharedComponents -ExePath 'C:\Beamer\Beamer.exe' -UserSid '{USER}'
$script:calls -join '|'
"""
        result = run_powershell(MAINTENANCE, body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout.strip()

    def test_gameinput_task_goes_only_with_the_last_account(self):
        self.assertEqual(self.removal(False), "gameinput:True")
        self.assertEqual(self.removal(True), f"approvals:{USER}")
        source = MAINTENANCE.read_text(encoding="utf-8")
        entry = source[source.index("if ($MyInvocation.InvocationName -ne '.') {"):]
        self.assertNotIn("Update-BeamerGameInputRecovery -Remove", entry)
        self.assertLess(entry.index("Remove-BeamerFirewall"), entry.index("Remove-BeamerSharedComponents"))
        self.assertLess(entry.index("Remove-BeamerSharedComponents"), entry.index("Remove-BeamerProtectedMaintenanceCopy"))

    def secure_removal(self, shared=False, manager="exit 0", service=False):
        with tempfile.TemporaryDirectory(prefix="beamer-secure-") as directory:
            root = Path(directory).resolve()
            if manager:
                (root / "Manage-SecureDesktop.ps1").write_text(
                    "param($Action)\n$Action | Set-Content (Join-Path $PSScriptRoot 'ran.txt')\n" + manager, encoding="utf-8")
            body = rf"""
function Test-BeamerUsedByAnotherAccount([string]$ExePath, [string]$UserSid) {{ return ${str(shared).lower()} }}
function Get-BeamerSecureDirectory {{ return '{str(root).replace("'", "''")}' }}
function Get-Service {{ param($Name, $ErrorAction) if (${str(service).lower()}) {{ return $Name }} }}
Remove-BeamerSecureDesktop -ExePath 'C:\Beamer\Beamer.exe' -UserSid '{USER}'
"""
            result = run_powershell(MAINTENANCE, body)
            ran = root / "ran.txt"
            return result.returncode == 0, ran.read_text(encoding="utf-8-sig").strip() if ran.is_file() else None

    @unittest.skipUnless(os.name == "nt", "Runs Windows PowerShell")
    def test_secure_desktop_goes_first_and_only_with_the_last_account(self):
        self.assertEqual(self.secure_removal(), (True, "Remove"))
        self.assertEqual(self.secure_removal(manager="exit 1"), (False, "Remove"))
        self.assertEqual(self.secure_removal(shared=True), (True, None))
        self.assertEqual(self.secure_removal(manager=""), (True, None))
        self.assertEqual(self.secure_removal(manager="", service=True), (False, None))
        source = MAINTENANCE.read_text(encoding="utf-8")
        entry = source[source.index("if ($MyInvocation.InvocationName -ne '.') {"):]
        self.assertLess(entry.index("Assert-BeamerTargetExe"), entry.index("if ($Remove.IsPresent) { Remove-BeamerSecureDesktop"))
        self.assertLess(entry.index("if ($Remove.IsPresent) { Remove-BeamerSecureDesktop"), entry.index("Update-BeamerAutostart"))

    def left(self, tasks="", rules="", shared=False):
        result = run_powershell(MAINTENANCE, rf"""
function Test-BeamerUsedByAnotherAccount([string]$ExePath, [string]$UserSid) {{ return ${str(shared).lower()} }}
function Task($TaskName, $Execute, $TaskPath = '\') {{ [pscustomobject]@{{ TaskName = $TaskName; TaskPath = $TaskPath; Actions = @([pscustomobject]@{{ Execute = $Execute }}) }} }}
function Rule($DisplayName, $Program) {{ [pscustomobject]@{{ DisplayName = $DisplayName; Program = $Program }} }}
function Get-ScheduledTask {{ param($ErrorAction) Task 'Other' 'C:\Beamer\Beamer.exe'; {tasks} }}
function Get-NetFirewallRule {{ param($ErrorAction) Rule 'Other' 'C:\Beamer\Beamer.exe'; {rules} }}
function Get-NetFirewallApplicationFilter {{ param([Parameter(ValueFromPipeline=$true)]$InputObject) process {{ $InputObject }} }}
Test-BeamerAdministratorPartsLeft -ExePath 'C:\Beamer\Beamer.exe' -UserSid '{USER}'
""")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout.strip()

    @unittest.skipUnless(os.name == "nt", "Windows path rules require Windows")
    def test_only_this_beamers_rules_and_tasks_count_as_left(self):
        for facts, expected in (
                ({}, "False"),
                ({"tasks": r"Task 'Beamer-PC-alex' 'c:\beamer\beamer.exe'"}, "True"),
                ({"tasks": r"Task 'Beamer-PC-sam' 'C:\Users\sam\Beamer.exe'"}, "False"),
                ({"tasks": r"Task 'Beamer' 'C:\Beamer\Beamer.exe' '\Folder\'"}, "False"),
                ({"tasks": "Task 'Beamer-GameInputRecovery' 'powershell.exe'"}, "True"),
                ({"tasks": "Task 'Beamer-GameInputRecovery' 'powershell.exe'", "shared": True}, "False"),
                ({"rules": r"Rule 'Beamer Pairing (TCP-In)' 'c:\beamer\Beamer.exe'"}, "True"),
                ({"rules": r"Rule 'Beamer Pairing (TCP-In)' 'C:\Users\sam\Beamer.exe'"}, "False")):
            with self.subTest(facts):
                self.assertEqual(self.left(**facts), expected)

    @unittest.skipUnless(os.name == "nt", "Reads Windows tasks and firewall rules")
    def test_what_is_left_can_be_read_without_administrator_permission(self):
        result = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(MAINTENANCE),
             "-CheckLeft", "-ExePath", r"C:\Users\alex\AppData\Local\Beamer\Beamer.exe", "-UserSid", USER],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(result.stdout.strip(), ("left", "none"))

    def test_leaving_account_takes_only_its_own_approvals(self):
        body = rf"""
$script:calls = @()
function Get-BeamerProfileImagePath([string]$UserSid) {{ return 'C:\Users\alex' }}
function Get-BeamerSecureApprovalSource {{ return $script:source }}
function Disable-BeamerSecureDesktop {{ $script:calls += $script:source }}
foreach ($script:source in @('C:\Users\alex\AppData\Roaming\Beamer\settings.json',
    'C:\Users\alexander\AppData\Roaming\Beamer\settings.json', $null)) {{
    Remove-BeamerDepartingApprovals -UserSid '{USER}'
}}
$script:calls -join '|'
"""
        result = run_powershell(MAINTENANCE, body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), r"C:\Users\alex\AppData\Roaming\Beamer\settings.json")
        source = MAINTENANCE.read_text(encoding="utf-8")
        for name in ("Get-BeamerSecureApprovalSource", "Disable-BeamerSecureDesktop"):
            function = source[source.index(f"function {name}"):]
            function = function[:function.index("\n}\n")]
            self.assertIn("Assert-BeamerPlainPath", function)
            self.assertIn("Get-BeamerSecureDirectory", function)

    def approval_source(self, worker, grants=True):
        with tempfile.TemporaryDirectory(prefix="beamer-approvals-") as directory:
            root = Path(directory).resolve()
            (root / "BeamerSecure.exe").write_text("stand-in")
            if grants:
                (root / "grants.dat").write_text("stand-in")
            path = str(root).replace("'", "''")
            body = rf"""
function Get-BeamerSecureDirectory {{ return '{path}' }}
function Get-BeamerSecureStateDirectory {{ return '{path}' }}
function Join-Path([string]$Path, [string]$ChildPath) {{
    if ($ChildPath -eq 'BeamerSecure.exe') {{ return 'Invoke-StandInWorker' }}
    return [IO.Path]::Combine($Path, $ChildPath)
}}
function Assert-BeamerPlainPath([string]$Path) {{}}
function Test-Path([string]$LiteralPath, $PathType) {{
    return $LiteralPath -eq 'Invoke-StandInWorker' -or [IO.File]::Exists($LiteralPath)
}}
function Invoke-StandInWorker([string]$Mode) {{ {worker} }}
try {{ "source:$(Get-BeamerSecureApprovalSource)" }} catch {{ "refused:$($_.Exception.Message)" }}
"""
            result = run_powershell(MAINTENANCE, body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout.strip()

    def test_approvals_that_cannot_be_read_are_never_taken_as_none(self):
        answer = """'{"source_settings":"C:\\\\Users\\\\alex\\\\s.json"}'"""
        self.assertEqual(self.approval_source(f"$global:LASTEXITCODE = 0; {answer}"), r"source:C:\Users\alex\s.json")
        self.assertEqual(self.approval_source(
            f"if ($Mode -eq '--firewall-scope') {{ $global:LASTEXITCODE = 0; {answer} }} else {{ $global:LASTEXITCODE = 2 }}"),
            r"source:C:\Users\alex\s.json")
        self.assertIn("refused:Beamer could not tell whose", self.approval_source("$global:LASTEXITCODE = 1"))
        self.assertEqual(self.approval_source("throw 'asked without grants'", grants=False), "source:")

    def test_silent_setup_never_waits_on_a_message(self):
        self.assertEqual(re.findall(r"(?<![A-Za-z])MsgBox\(", SETUP), [])
        self.assertEqual(SETUP.count("SuppressibleMsgBox("), 1)

    @unittest.skipUnless(os.name == "nt", "Reads the Windows registry")
    def test_check_answers_without_administrator_permission(self):
        result = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(MAINTENANCE),
             "-CheckShared", "-ExePath", r"C:\Users\alex\AppData\Local\Beamer\Beamer.exe", "-UserSid", USER],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(result.stdout.strip(), ("shared", "alone"))

    def test_uninstall_asks_before_removing_the_shared_service(self):
        step = code_function("procedure CurUninstallStepChanged")
        self.assertLess(step.index("CheckSharedUse(InstallingUserSid, SharedUse, Message)"),
                        step.index("WithSecureDesktop := not SharedUse;"))
        self.assertLess(step.index("WithSecureDesktop := not SharedUse;"), step.index("if WithSecureDesktop and"))
        self.assertLess(step.index("if WithSecureDesktop and"), step.index("RemoveSecureDesktop"))
        check = code_function("function CheckSharedUse")
        self.assertIn("-CheckShared", check)
        self.assertNotIn("runas", check)
        self.assertIn("(Answer = 'shared') or (Answer = 'alone')", check)


class StandardUserSetupContractTests(unittest.TestCase):

    def test_setup_never_runs_in_administrative_mode(self):
        self.assertIn("PrivilegesRequired=lowest", SETUP)
        self.assertNotIn("PrivilegesRequired=admin", SETUP)
        self.assertIsNone(re.search(r"(?m)^PrivilegesRequiredOverridesAllowed", SETUP))
        self.assertIsNone(re.search(r"(?m)^PrivilegesRequired=(?!lowest$)", SETUP))
        self.assertIn("Uninstallable=not IsMachinePass", SETUP)

    def test_everything_for_the_user_is_installed_only_by_the_user_pass(self):
        for name in ("[Icons]", "[InstallDelete]", "[Registry]"):
            for line in section(name).splitlines():
                if line.startswith(("Name:", "Root:", "Type:")):
                    with self.subTest(section=name, line=line):
                        self.assertIn("Check: IsUserPass", line)
        for line in section("[Files]").splitlines():
            if not line.startswith("Source:") or "dontcopy" in line:
                continue
            with self.subTest(line=line):
                if "Beamer\\Maintenance" in line:
                    self.assertIn("Check: IsMachinePass", line)
                elif "{commonpf64}" in line:
                    self.assertIn("Check: SecureDesktopWanted", line)
                elif "{code:GetUninstallDirectory}" in line:
                    self.assertIn("Check: HasSeparateUninstaller", line)
                else:
                    self.assertIn('DestDir: "{app}', line)
                    self.assertIn("Check: IsUserPass", line)
        self.assertIn("Result := MachinePass and", code_function("function SecureDesktopWanted"))
        for name in ("function IsSilentUpgrade", "function IsInteractiveLaunch", "function HasSeparateUninstaller"):
            self.assertIn("not MachinePass and", code_function(name))
        self.assertIn("if MachinePass then Exit;", code_function("function IsUpdateRelaunch"))

    def test_same_user_admin_and_standard_user_take_one_route(self):
        initialise = code_function("function InitializeSetup")
        self.assertLess(initialise.index("{param:BEAMERMACHINE|0}"), initialise.index("CheckSignedInUser('', Message)"))
        self.assertLess(initialise.index("CheckSignedInUser('', Message)"), initialise.index("Get-InstallDirectory.ps1"))
        check = code_function("function CheckSignedInUser")
        self.assertIn("-CheckIdentityOnly", check)
        self.assertLess(check.index("Output := LastLine(Output)"), check.index("IsPlainSid(Output)"))
        self.assertIn("InstallingUserSid := Output", check)
        self.assertNotIn("Beamer must be installed by the signed-in user", SETUP)

    def test_standard_user_administrator_pass_is_the_same_setup_with_fixed_values(self):
        machine = code_function("function RunMachinePass")
        self.assertIn("ShellExec('runas', ExpandConstant('{srcexe}')", machine)
        self.assertIn("/BEAMERMACHINE=1 /BEAMERUSER=' + InstallingUserSid", machine)
        self.assertIn("/BEAMEREXE=\"' + ExpandConstant('{app}\\Beamer.exe') + '\"'", machine)
        self.assertIn("ewWaitUntilTerminated", machine)
        self.assertIn("(ResultCode = 0)", machine)
        steps = code_function("procedure CurStepChanged")
        self.assertLess(steps.index("CleanOldBeamToDlls('{#ShellDllName}')"), steps.index("RunMachinePass(ResultCode)"))
        self.assertLess(steps.index("RunMachinePass(ResultCode)"), steps.index("'--enable-autostart'"))
        self.assertIn("RaiseException(Failure)", steps)
        self.assertIn("Exec(ExpandConstant('{app}\\Beamer.exe'), '--enable-autostart'", steps)

    def test_administrator_pass_confirms_the_user_before_acting(self):
        initialise = code_function("function InitializeMachinePass")
        self.assertLess(initialise.index("if not IsAdmin"), initialise.index("CheckSignedInUser(InstallingUserSid"))
        for check in ("IsPlainSid(InstallingUserSid)", "Pos('\"', MachineExe)", "Pos('%', MachineExe)",
                      "'Beamer.exe'", "FileExists(MachineExe)"):
            self.assertIn(check, initialise)
        self.assertIn("InstallDirectory := ExpandConstant('{tmp}\\machine-pass')", initialise)
        prepare = code_function("function PrepareToInstall")
        self.assertLess(prepare.index("if not MachinePass then Exit;"), prepare.index("SecurePathIsPlain"))
        self.assertLess(prepare.index("SecurePathIsPlain"), prepare.index("RunSecureAction(SecureAction('Prepare'))"))

    def test_administrator_pass_runs_maintenance_from_its_own_temporary_folder(self):
        steps = code_function("procedure RunMachineSteps")
        self.assertIn("ExtractTemporaryFile('Install-Maintenance.ps1')", steps)
        self.assertIn("ExpandConstant('{tmp}\\Install-Maintenance.ps1')", steps)
        self.assertIn("-UserSid ' +\n    InstallingUserSid", steps)
        self.assertNotIn("{app}", steps)
        self.assertLess(steps.index("RunSecureAction(SecureAction('Install'))"), steps.index("Install-Maintenance.ps1"))
        self.assertIn('Source: "Install-Maintenance.ps1"; Flags: dontcopy', SETUP)
        self.assertIn('Source: "{#SignedScriptsDir}\\Install-Maintenance.ps1"; Flags: dontcopy', SETUP)

    def test_every_elevated_command_is_a_fixed_target(self):
        targets = re.findall(r"ShellExec\('runas', ([^,]+),", SETUP)
        self.assertEqual(sorted(targets), ["ExpandConstant('{srcexe}')", "PowerShellPath", "PowerShellPath"])
        remove = code_function("function RemoveSecureDesktop")
        self.assertIn("{commonpf64}\\Beamer Secure Desktop\\Manage-SecureDesktop.ps1", remove)
        self.assertLess(remove.index("SecurePathIsPlain"), remove.index("ShellExec('runas'"))
        self.assertNotIn("Beamer.exe", remove)

    def test_silent_upgrade_keeps_silence_and_the_service_in_use(self):
        machine = code_function("function RunMachinePass")
        self.assertIn("if WizardSilent then\n    Params := '/VERYSILENT /SUPPRESSMSGBOXES ' + Params", machine)
        self.assertIn("if SecureDesktopRequested then Params := Params + ' /BEAMERSECURE=1'", machine)
        requested = code_function("function SecureDesktopRequested")
        self.assertIn("WizardIsTaskSelected('securedesktop') or SecureWasInstalled", requested)
        relaunch = code_function("procedure RelaunchBeamer")
        self.assertIn("if not (IsUpdateRelaunch or IsSilentUpgrade) then Exit;", relaunch)
        self.assertIn("ExecAsOriginalUser(ExpandConstant('{app}\\Beamer.exe'), '--task-start --hidden'", relaunch)
        steps = code_function("procedure CurStepChanged")
        self.assertLess(steps.index("RaiseException(Failure)"), steps.index("RelaunchBeamer"))

    def test_upgrade_from_an_administrator_mode_install_gets_a_user_uninstaller(self):
        self.assertIn("UninstallFilesDir={code:GetUninstallDirectory}", SETUP)
        registered = code_function("function InstalledForAllUsers")
        self.assertIn("InstalledIn(HKLM64) or InstalledIn(HKLM32)", registered)
        self.assertIn("{9A4E2B1F-4309-4E65-B86D-C7B9F4F64D01}_is1", code_function("function InstalledValue"))
        choose = code_function("procedure ChooseUninstallDirectory")
        self.assertIn("InstalledForAllUsers", choose)
        self.assertIn("not InstalledIn(HKCU)", choose)
        self.assertIn("'Uninstall'", choose)
        steps = code_function("procedure CurStepChanged")
        self.assertNotIn("ssInstall ", steps)
        self.assertLess(steps.index("RunMachinePass(ResultCode)"), steps.index("RemoveOldAdministratorUninstaller"))
        self.assertLess(steps.index("RaiseException(Failure)"), steps.index("RemoveOldAdministratorUninstaller"))
        remove = code_function("procedure RemoveOldAdministratorUninstaller")
        self.assertLess(remove.index("InstalledForAllUsers"), remove.index("DeleteFile"))

    def test_uninstall_runs_as_the_user_and_elevates_only_fixed_scripts(self):
        self.assertNotIn("[UninstallRun]", SETUP)
        copies = [line for line in section("[Files]").splitlines() if "Beamer\\Maintenance" in line]
        self.assertEqual(len(copies), 2)
        for line in copies:
            self.assertIn('DestDir: "{commonpf64}\\Beamer\\Maintenance\\{code:GetInstallingUserSid}"', line)
            self.assertIn("Check: IsMachinePass", line)
        maintenance = code_function("procedure RemoveMachineMaintenance")
        self.assertIn("ExpandConstant('{commonpf64}\\Beamer\\Maintenance\\') + UserSid + '\\Install-Maintenance.ps1'", code_function("function MaintenanceCopy"))
        self.assertIn("SecurePathIsPlain(MaintenanceCopy(UserSid))", code_function("function HasMaintenanceCopy"))
        self.assertIn("MaintenanceCopy(UserSid)", maintenance)
        self.assertIn("ShellExec('runas', PowerShellPath", maintenance)
        self.assertIn("-Remove'", maintenance)
        step = code_function("procedure CurUninstallStepChanged")
        self.assertLess(step.index("CheckSignedInUserWith(UninstallScript('Invoke-InstallMaintenance.ps1'), ''"),
                        step.index("RemoveMachineMaintenance"))
        self.assertLess(step.index("if HasCopy then RemoveMachineMaintenance(InstallingUserSid, WithSecureDesktop)"), step.index("RemoveSecureDesktop"))
        source = MAINTENANCE.read_text(encoding="utf-8")
        self.assertIn("Remove-BeamerProtectedMaintenanceCopy -ScriptRoot $PSScriptRoot -UserSid $UserSid", source)
        cleanup = source[source.index("function Remove-BeamerProtectedMaintenanceCopy"):source.index("if ($MyInvocation.InvocationName")]
        self.assertLess(cleanup.index("ReparsePoint"), cleanup.index("Remove-Item"))
        self.assertIn("$base = Get-BeamerMaintenanceBase", cleanup)
        base = source[source.index("function Get-BeamerMaintenanceBase"):source.index("function Get-BeamerSecureDirectory")]
        self.assertIn("SpecialFolder]::ProgramFiles", base)
        self.assertIn('Type: filesandordirs; Name: "{localappdata}\\Beamer\\Updates"', section("[UninstallDelete]"))
        self.assertNotIn("{commonpf64}", section("[UninstallDelete]"))
        step = code_function("procedure CurUninstallStepChanged")
        self.assertIn("RemoveSecureDesktop", step)
        manager = (WIN_APP / "Manage-SecureDesktop.ps1").read_text(encoding="utf-8")
        remove = manager[manager.index("'Remove' {"):]
        self.assertLess(remove.index("Invoke-Sc @('delete', $ServiceName)"), remove.index("Remove-InstalledFiles $InstallDir"))
        self.assertLess(remove.index("Assert-PlainPath $item.FullName }\n            Remove-InstalledFiles $InstallDir"),
                        remove.index("Write-Output"))

    def test_pascal_comments_hold_no_braces(self):
        code = SETUP[SETUP.index("[Code]"):]
        without_strings = re.sub(r"'[^'\n]*'", "''", code)
        for comment in re.findall(r"\{[^}]*\}", without_strings):
            if comment.startswith("{#"):
                continue
            self.assertNotIn("{", comment[1:], comment)

    def test_administrator_pass_locks_temp_dir_and_hardens_invocation(self):
        initialise = code_function("function InitializeMachinePass")
        self.assertLess(initialise.index("if not IsAdmin"), initialise.index("HasDisallowedMachineSwitch"))
        self.assertLess(initialise.index("HasDisallowedMachineSwitch"), initialise.index("LockAdminTempDir"))
        self.assertLess(initialise.index("LockAdminTempDir"), initialise.index("CheckSignedInUser(InstallingUserSid"))
        self.assertIn("(SecureFlag <> '00') and (SecureFlag <> '10') and (SecureFlag <> '11')", initialise)
        self.assertIn("HasControlOrTraversal(MachineExe)", initialise)
        self.assertIn("SecurePathIsPlain(MachineExe)", initialise)
        lock = code_function("function LockAdminTempDir")
        self.assertIn("SecurePathIsPlain(TempDir)", lock)
        self.assertIn("'O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)'", lock)
        self.assertIn("SetNamedSecurityInfoW(TempDir, 1, $80000005", lock)
        self.assertIn("LocalFree(SD)", lock)
        disallowed = code_function("function HasDisallowedMachineSwitch")
        self.assertIn("'/NOREDIRECTIONGUARD'", disallowed)
        prepare = code_function("function PrepareToInstall")
        self.assertLess(prepare.index("if not MachinePass then Exit;"),
                        prepare.index("{commonpf64}\\Beamer\\Maintenance\\"))
        self.assertLess(prepare.index("{commonpf64}\\Beamer\\Maintenance\\"),
                        prepare.index("#ifdef SecureDesktop"))
        remove = code_function("procedure RemoveMachineMaintenance")
        self.assertIn("SecurePathIsPlain(MaintenanceCopy(UserSid))", code_function("function HasMaintenanceCopy"))
        step = code_function("procedure CurUninstallStepChanged")
        self.assertLess(step.index("HasCopy := HasMaintenanceCopy(InstallingUserSid)"), step.index("if HasCopy then RemoveMachineMaintenance"))
        for fn in ("function RunScript", "function RunSecureAction"):
            body = code_function(fn)
            self.assertIn("'/D /V:OFF /S /C \"\"'", body)
            self.assertIn("ExpandConstant('{sys}')", body)
        for call in re.findall(r"ShellExec\('runas',[^;]+", SETUP):
            self.assertIn("ExpandConstant('{sys}')", call)
        self.assertIn("Get-ChildItem -Force -LiteralPath $expected -Recurse",
                      MAINTENANCE.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
