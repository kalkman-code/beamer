"""Execute Windows destination selection with synthetic registry results; no host mutations."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(shutil.which('pwsh') or shutil.which('powershell'), 'PowerShell is required')
class InstallDirectoryTests(unittest.TestCase):
    def probe(self, body):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / 'probe.ps1'
            resolver = str(ROOT / 'win_app/Get-InstallDirectory.ps1').replace("'", "''")
            source.write_text("$ErrorActionPreference = 'Stop'\n. '" + resolver + "'\n" + body)
            return subprocess.run([shutil.which('pwsh') or shutil.which('powershell'),
                                   '-NoProfile', '-NonInteractive', '-File', str(source)],
                                  env=dict(os.environ, LOCALAPPDATA=temporary),
                                  text=True, capture_output=True, timeout=20)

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

    def test_both_installers_use_the_resolver_and_setup_cannot_choose_a_second_path(self):
        setup = (ROOT / 'win_app/Beamer-Setup.iss').read_text()
        source = (ROOT / 'win_app/Install-Beamer.ps1').read_text()
        self.assertIn('Get-InstallDirectory.ps1', setup)
        self.assertIn('Get-InstallDirectory.ps1', source)
        self.assertIn('DisableDirPage=yes', setup)
        self.assertIn('WizardForm.DirEdit.Text := InstallDirectory;', setup)


if __name__ == '__main__':
    unittest.main()
