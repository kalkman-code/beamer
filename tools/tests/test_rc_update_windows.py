"""Run the RC update helper against real old/new files in an isolated directory."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(os.name == "nt", "The real update fixture requires Windows")
class WindowsUpdateFixtureTests(unittest.TestCase):
    def test_two_updates_replace_one_custom_install_and_keep_no_backup(self):
        compiler = Path(os.environ.get("NEXTQT_ISCC") or
                        Path(os.environ["LOCALAPPDATA"]) / "Programs/Inno Setup 6/ISCC.exe")
        if not compiler.is_file():
            self.skipTest("The installed Inno Setup compiler is required")
        (ROOT / "renders").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="NEXTQT-update-", dir=ROOT / "renders") as directory:
            fixture = Path(directory)
            (fixture / "tools").mkdir()
            (fixture / "win_app").mkdir()
            shutil.copyfile(ROOT / "tools/rc_install_windows.ps1", fixture / "tools/rc_install_windows.ps1")
            shutil.copyfile(ROOT / "tools/run_folder.ps1", fixture / "tools/run_folder.ps1")
            resolver = (ROOT / "win_app/Get-InstallDirectory.ps1").read_text()
            # Keep the real resolver; replace only the host registry boundary.
            boundary = "\nfunction Get-BeamerRegisteredDirectory { param($Hive, $View) return $env:NEXTQT_REGISTERED }\n"
            resolver = resolver.replace("\nif ($OutputFile) {", boundary + "\nif ($OutputFile) {")
            (fixture / "win_app/Get-InstallDirectory.ps1").write_text(resolver)
            source = (ROOT / "win_app/Beamer-Setup.iss").read_text()
            parts = re.split(r"(?m)^(\[[^\]]+\])\s*$", source)
            sections = dict(zip(parts[1::2], parts[2::2]))
            setup = re.sub(r"(?m)^(?:AppId|AppName|AppMutex|SetupIconFile|OutputBaseFilename|ChangesAssociations|Uninstallable)=.*\n", "", sections["[Setup]"])
            code = sections["[Code]"]
            elevate = re.search(r"  Result := ShellExec\('runas', ExpandConstant\('\{srcexe\}'\).*?\(ResultCode = 0\);\n", code, re.S)
            self.assertIsNotNone(elevate, "Setup no longer starts its administrator pass")
            code = code.replace(elevate.group(0), "  ResultCode := 0;\n  Result := True;\n")
            clear = "  CleanOldBeamToDlls('{#ShellDllName}');\n  ClearUnpackedCopies;\n"
            self.assertEqual(code.count(clear), 1)
            code = code.replace(clear, "  CleanOldBeamToDlls('{#ShellDllName}');\n")
            version = (ROOT / "VERSION").read_text().strip()
            fixture_source = (
                f'#define AppVersion "{version}"\n#define NumericVersion "{version.split("-")[0]}"\n'
                '#define ShellDllName "fixture-shell.dll"\n#define BeamerExeHash "fixture"\n[Setup]\n' + setup +
                '\nAppId=NEXTQT-isolated-update-fixture\nAppName=NEXTQT isolated update fixture\n'
                'OutputDir=.\nOutputBaseFilename=setup\nUninstallable=no\nUsePreviousTasks=no\n'
                'CloseApplications=no\nRestartApplications=no\n'
                '[Languages]\n' + sections["[Languages]"] + '[Tasks]\n' + sections["[Tasks]"] +
                '[Files]\nSource: "dist/Beamer.exe"; DestDir: "{app}"; Flags: ignoreversion\n'
                'Source: "win_app/Get-InstallDirectory.ps1"; Flags: dontcopy\n'
                'Source: "Invoke-InstallMaintenance.ps1"; Flags: dontcopy\n'
                'Source: "Invoke-InstallMaintenance.ps1"; DestDir: "{app}"; Flags: ignoreversion\n'
                '[Code]\n' + code
            )
            (fixture / "fixture.iss").write_text(fixture_source)
            (fixture / "Invoke-InstallMaintenance.ps1").write_text(
                "param([string]$ExePath, [switch]$CheckIdentityOnly, [string]$UserSid)\n"
                "[Console]::Out.WriteLine([Security.Principal.WindowsIdentity]::GetCurrent().User.Value)\nexit 0\n"
            )
            probe = fixture / "probe.ps1"
            probe.write_text(r'''
$ErrorActionPreference = 'Stop'
$fixture = $PSScriptRoot
$env:HOME = Join-Path $fixture 'home'
$env:USERPROFILE = $env:HOME
$env:TEMP = Join-Path $fixture 'temporary'
$env:TMP = $env:TEMP
$env:LOCALAPPDATA = Join-Path $fixture 'local'
$env:APPDATA = Join-Path $fixture 'roaming'
$env:BEAMER_RUN_ROOT = Join-Path $fixture 'runs'
$env:NEXTQT_REGISTERED = Join-Path $fixture 'custom path/Beamer'
$app = $env:NEXTQT_REGISTERED
$menu = Join-Path $env:APPDATA 'Microsoft/Windows/Start Menu/Programs'
New-Item -ItemType Directory -Path $app,$menu,$env:HOME,$env:TEMP -Force | Out-Null
[IO.File]::WriteAllText((Join-Path $app 'Beamer.exe'), 'old executable')
[IO.File]::WriteAllText((Join-Path $app '.hidden'), 'old hidden state')
[IO.File]::WriteAllText((Join-Path $menu 'Beamer.lnk'), 'fixture menu entry')
$installer = Join-Path $fixture 'setup.exe'
New-Item -ItemType Directory -Path (Join-Path $fixture 'dist') | Out-Null
function Get-ScheduledTask { @() }
function Get-ItemProperty {
    param($LiteralPath,$ErrorAction)
    [pscustomobject]@{ InstallLocation = $app }
}
function Get-Process {
    param($Name,$ErrorAction)
    $process = [pscustomobject]@{ Id = -1; Path = (Join-Path $fixture 'unrelated/Beamer.exe') }
    $process
}
function Stop-Process {
    param([Parameter(ValueFromPipeline=$true)]$InputObject,[switch]$Force,[switch]$PassThru)
    process { throw 'Update tried to stop an unrelated application' }
}
$nativeStartProcess = Get-Command Microsoft.PowerShell.Management\Start-Process
function Start-Process {
    param($FilePath,$ArgumentList,$WindowStyle,[switch]$Wait,[switch]$PassThru)
    if ($WindowStyle -ne 'Hidden') { throw 'Update opened a console window' }
    & $nativeStartProcess -FilePath $FilePath -ArgumentList $ArgumentList -WindowStyle Hidden -Wait -PassThru
}
foreach ($version in @('new executable','newer executable')) {
    $candidate = Join-Path $fixture 'dist/Beamer.exe'
    [IO.File]::WriteAllText($candidate, $version)
    & $env:NEXTQT_ISCC /Qp (Join-Path $fixture 'fixture.iss')
    if ($LASTEXITCODE -ne 0) { throw 'Fixture Inno compilation failed' }
    & (Join-Path $fixture 'tools/rc_install_windows.ps1') -Installer $installer `
        -ExpectedSha256 (Get-FileHash $installer).Hash `
        -ExpectedExeSha256 (Get-FileHash $candidate).Hash
    if ($version -eq 'newer executable') {
        $alternate = Join-Path $fixture 'alternate path'
        $redirect = & $nativeStartProcess -FilePath $installer -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/NORESTARTAPPLICATIONS', '/TASKS=""', ('/DIR="' + $alternate + '"')) -WindowStyle Hidden -Wait -PassThru
        if ($redirect.ExitCode -ne 0 -or (Test-Path -LiteralPath $alternate)) { throw 'Product installer allowed /DIR to create another installation' }
    }
    if ([IO.File]::ReadAllText((Join-Path $app 'Beamer.exe')) -ne $version) { throw 'Installed bytes did not change' }
    $executables = @(Get-ChildItem -LiteralPath $fixture -Filter Beamer.exe -Recurse -File | Where-Object { $_.FullName -ne $candidate })
    if ($executables.Count -ne 1 -or $executables[0].FullName -ne (Join-Path $app 'Beamer.exe')) { throw 'Update left another executable copy' }
    if (Test-Path (Join-Path $env:LOCALAPPDATA 'Beamer')) { throw 'Custom install created a default second installation' }
    if (@(Get-ChildItem -LiteralPath $fixture -Filter *.zip -Recurse -File).Count) { throw 'Update kept a backup' }
}
if (@(Get-ChildItem -LiteralPath $env:BEAMER_RUN_ROOT -Filter install.log -Recurse -File).Count -ne 2) { throw 'Each update must log to its own run folder' }
Write-Output 'PASS real Inno updates replaced one custom install; /DIR override refused; no backup kept; unrelated process untouched'
''', encoding="utf-8-sig")
            powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            environment = dict(os.environ)
            environment["PSModulePath"] = str(powershell.parent / "Modules")
            environment["NEXTQT_ISCC"] = str(compiler)
            result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                     "-File", str(probe)], env=environment, capture_output=True, text=True, timeout=300)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("PASS real Inno updates", result.stdout)


if __name__ == "__main__":
    unittest.main()
