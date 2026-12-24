"""Execute Windows destination selection with synthetic registry results; no host mutations."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest
from core.tests import waiting

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(shutil.which('pwsh') or shutil.which('powershell'), 'PowerShell is required')
class InstallDirectoryTests(unittest.TestCase):
    def probe(self, body, shell=None):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / 'probe.ps1'
            resolver = str(ROOT / 'win_app/Get-InstallDirectory.ps1').replace("'", "''")
            source.write_text("$ErrorActionPreference = 'Stop'\n. '" + resolver + "'\n" + body)
            return subprocess.run([shell or shutil.which('pwsh') or shutil.which('powershell'),
                                   '-NoProfile', '-NonInteractive', *(['-ExecutionPolicy', 'Bypass'] if shell else []), '-File', str(source)],
                                  env=dict(os.environ, LOCALAPPDATA=temporary),
                                  text=True, capture_output=True, timeout=waiting.HANG_SECONDS)

    def test_first_install_and_two_updates_use_the_same_directory(self):
        result = self.probe('''
function Get-BeamerRegisteredDirectory { param($Hive, $View) }
$first = Get-BeamerInstallDirectory
New-Item -ItemType Directory -Path $first | Out-Null
$exe = Join-Path $first 'Beamer.exe'
Set-Content $exe 'old'
function Get-BeamerRegisteredDirectory { param($Hive, $View)
    if ($Hive -eq 'CurrentUser' -and $View -eq 'Registry32') { return $first }
}
foreach ($version in @('new', 'newer')) {
    $next = Get-BeamerInstallDirectory
    if ($next -ne $first) { throw 'Update chose another installation' }
    Set-Content (Join-Path $next 'Beamer.exe') $version
}
if (@(Get-ChildItem $env:LOCALAPPDATA -Filter Beamer.exe -Recurse).Count -ne 1) { throw 'Duplicate' }
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_registered_custom_path_is_reused_without_deleting_a_user_copy(self):
        result = self.probe('''
$custom = Join-Path $env:LOCALAPPDATA 'Custom'
$userCopy = Join-Path $env:LOCALAPPDATA 'My copy'
New-Item -ItemType Directory $userCopy | Out-Null
Set-Content (Join-Path $userCopy 'Beamer.exe') 'user'
function Get-BeamerRegisteredDirectory { param($Hive, $View)
    return $custom
}
if ((Get-BeamerInstallDirectory) -ne $custom) { throw 'Lost existing path' }
if ((Get-Content (Join-Path $userCopy 'Beamer.exe')) -ne 'user') { throw 'Touched user copy' }
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_conflicting_registered_copies_are_refused(self):
        result = self.probe('''
function Get-BeamerRegisteredDirectory { param($Hive, $View)
    $name = if ($Hive -eq 'CurrentUser') { 'User' } else { 'Machine' }
    return Join-Path $env:LOCALAPPDATA $name
}
Get-BeamerInstallDirectory
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Multiple Beamer installation directories', result.stderr)

    def test_both_registry_views_are_checked_and_read_errors_never_create_a_new_install(self):
        result = self.probe('''
$script:views = @()
function Get-BeamerRegisteredDirectory { param($Hive, $View)
    $script:views += "$Hive/$View"
}
Get-BeamerInstallDirectory | Out-Null
if (@($script:views | Sort-Object -Unique).Count -ne 4) { throw 'Missed a registry view' }
function Get-BeamerRegisteredDirectory { param($Hive, $View) throw 'Synthetic access denied' }
Get-BeamerInstallDirectory
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Synthetic access denied', result.stderr)

    def test_relative_windows_paths_are_refused_and_filesystem_roots_keep_their_separator(self):
        result = self.probe(r'''
function Get-BeamerRegisteredDirectory { param($Hive, $View) return $script:registered }
foreach ($script:registered in @('C:Beamer', '\Beamer', 'relative/Beamer')) {
    $refused = $false
    try { Get-BeamerInstallDirectory | Out-Null } catch { $refused = $true }
    if (-not $refused) { throw 'Accepted a directory relative to the current drive or working directory' }
}
$script:registered = [IO.Path]::GetPathRoot($env:LOCALAPPDATA)
if ((Get-BeamerInstallDirectory) -ne $script:registered) { throw 'Removed filesystem root separator' }
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_an_administrator_mode_entry_counts_only_for_its_own_user(self):
        result = self.probe(r'''
$own = Join-Path $env:LOCALAPPDATA 'Beamer'
$script:machine = Join-Path ([IO.Path]::GetTempPath()) 'admin-profile-gh100'
$script:user = $null
function Get-BeamerRegisteredDirectory { param($Hive, $View)
    if ($View -ne 'Registry64') { return }
    if ($Hive -eq 'LocalMachine') { return $script:machine }
    return $script:user
}
if ((Get-BeamerInstallDirectory) -ne $own) { throw 'Followed another account into its folder' }
$script:machine = $own
if ((Get-BeamerInstallDirectory) -ne $own) { throw 'Lost this user''s administrator-mode install' }
$script:machine = Join-Path ([IO.Path]::GetTempPath()) 'Custom Beamer'
$script:user = $script:machine
if ((Get-BeamerInstallDirectory) -ne $script:user.TrimEnd('\', '/')) { throw 'Lost a custom folder this user registered' }
$script:user = Join-Path $env:LOCALAPPDATA 'Mine'
$script:machine = Join-Path $env:LOCALAPPDATA 'Other'
$refused = $false
try { Get-BeamerInstallDirectory | Out-Null } catch { $refused = $true }
if (-not $refused) { throw 'Chose between two of this user''s folders' }
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    CUSTOM_ENTRY = r'''
$script:custom = Join-Path ([IO.Path]::GetTempPath()) ('beamer-custom-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $script:custom | Out-Null
$script:custom = (Get-Item -LiteralPath $script:custom).FullName
Set-Content -LiteralPath (Join-Path $script:custom 'Beamer.exe') 'old'
$env:LOCALAPPDATA = Join-Path $script:custom 'profile'
$script:shell = $null
$script:owner = 'S-1-5-32-544'
$script:machine = $script:custom
function Get-BeamerRegisteredDirectory { param($Hive, $View)
    if ($Hive -eq 'LocalMachine' -and $View -eq 'Registry64') { return $script:machine }
}
function Get-BeamerShellExtensionDirectory { return $script:shell }
function Get-BeamerFileOwner { param($Path) return $script:owner }
function Get-BeamerCurrentSid { return 'S-1-5-21-1-2-3-1001' }
try {
BODY
} finally { Remove-Item -LiteralPath $script:custom -Recurse -Force }
'''

    def test_an_old_custom_folder_that_is_this_users_is_reused(self):
        result = self.probe(self.CUSTOM_ENTRY.replace('BODY', r'''
$default = Join-Path $env:LOCALAPPDATA 'Beamer'
if ((Get-BeamerInstallDirectory) -ne $default) { throw 'Took a folder nothing ties to this user' }
$script:shell = $script:custom
if ((Get-BeamerInstallDirectory) -ne $script:custom) { throw 'Ignored the folder this user registered with Explorer' }
$script:shell = $null
$script:owner = 'S-1-5-21-1-2-3-1001'
if ((Get-BeamerInstallDirectory) -ne $script:custom) { throw 'Ignored the folder this user owns' }
$script:owner = 'S-1-5-21-1-2-3-1002'
if ((Get-BeamerInstallDirectory) -ne $default) { throw 'Took a folder another account owns' }
$script:shell = $script:custom
Remove-Item -LiteralPath (Join-Path $script:custom 'Beamer.exe')
if ((Get-BeamerInstallDirectory) -ne $default) { throw 'Followed an entry whose Beamer is gone' }
if (@(Get-ChildItem -Force -LiteralPath $script:custom -Filter 'beamer-*').Count) { throw 'Left a file behind' }
'''))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_an_old_custom_folder_this_user_cannot_update_is_refused_with_the_way_out(self):
        result = self.probe(self.CUSTOM_ENTRY.replace('BODY', r'''
$script:shell = $script:custom
function Test-BeamerDirectoryWritable { param($Directory) return $false }
$message = $null
try { Get-BeamerInstallDirectory | Out-Null } catch [InvalidOperationException] { $message = $_.Exception.Message }
if ($message -notlike "*$($script:custom)*Settings > Apps*No files were changed.") { throw "Wrong refusal: $message" }
'''))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        setup = (ROOT / 'win_app/Beamer-Setup.iss').read_text()
        self.assertIn('if Started and (ResultCode = 3) and', setup)

    @unittest.skipUnless(os.name == 'nt', 'Windows access rules')
    def test_another_accounts_unreadable_folder_does_not_stop_setup(self):
        result = self.probe(self.CUSTOM_ENTRY.replace('BODY', r'''
$icacls = Join-Path $env:SystemRoot 'System32\icacls.exe'
& $icacls $script:custom /inheritance:r | Out-Null
try {
    $readable = $true
    try { Get-Content -LiteralPath (Join-Path $script:custom 'Beamer.exe') | Out-Null } catch { $readable = $false }
    $chosen = Get-BeamerInstallDirectory
} finally { & $icacls $script:custom /reset /T | Out-Null }
if ($readable) { throw 'The folder stayed readable' }
if ($chosen -ne (Join-Path $env:LOCALAPPDATA 'Beamer')) { throw "Chose $chosen" }
'''), shutil.which('powershell'))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(os.name == 'nt', 'NTFS junctions require Windows')
    def test_an_old_custom_folder_behind_a_junction_is_refused(self):
        result = self.probe(self.CUSTOM_ENTRY.replace('BODY', r'''
$link = Join-Path $env:LOCALAPPDATA 'link'
New-Item -ItemType Directory -Path $env:LOCALAPPDATA | Out-Null
$target = Join-Path $script:custom 'target'
New-Item -ItemType Directory -Path $target | Out-Null
Set-Content -LiteralPath (Join-Path $target 'Beamer.exe') 'old'
New-Item -ItemType Junction -Path $link -Value $target | Out-Null
$env:LOCALAPPDATA = Join-Path $script:custom 'elsewhere'
$script:machine = $link
$script:shell = $link
$refused = $false
try { Get-BeamerInstallDirectory | Out-Null } catch [InvalidOperationException] { $refused = $true }
[IO.Directory]::Delete($link)
if (-not $refused) { throw 'Accepted a redirected folder' }
'''))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(os.name == 'nt', 'NTFS junctions require Windows')
    def test_setup_refuses_a_default_folder_behind_a_junction_and_says_why(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            (base / 'real' / 'Local').mkdir(parents=True)
            link = base / 'profile'
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(base / 'real')], check=True, capture_output=True)
            answer = base / 'answer.txt'
            for local, code in ((base / 'real' / 'Local', 0), (link / 'Local', 3)):
                body = "function Get-BeamerRegisteredDirectory { }\n"
                source = (ROOT / 'win_app/Get-InstallDirectory.ps1').read_text(encoding='utf-8')
                script = base / 'resolver.ps1'
                script.write_text(source.replace('if ($OutputFile) {', body + 'if ($OutputFile) {'), encoding='utf-8')
                result = subprocess.run([shutil.which('powershell'), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                                         '-File', str(script), '-OutputFile', str(answer)],
                                        env=dict(os.environ, LOCALAPPDATA=str(local)), text=True, capture_output=True, timeout=90)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                text = answer.read_text(encoding='utf-8-sig')
                self.assertEqual(text, str(local / 'Beamer') if code == 0
                                 else 'Installer maintenance refuses redirected paths. No files were changed.')
            os.rmdir(link)

    def test_both_installers_use_the_resolver_and_setup_cannot_choose_a_second_path(self):
        setup = (ROOT / 'win_app/Beamer-Setup.iss').read_text()
        source = (ROOT / 'win_app/Install-Beamer.ps1').read_text()
        self.assertIn('Get-InstallDirectory.ps1', setup)
        self.assertIn('Get-InstallDirectory.ps1', source)
        self.assertIn('DisableDirPage=yes', setup)
        self.assertIn('WizardForm.DirEdit.Text := InstallDirectory;', setup)


if __name__ == '__main__':
    unittest.main()
