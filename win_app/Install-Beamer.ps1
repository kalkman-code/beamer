param([string]$ModulesFile, [string]$Since)

$ErrorActionPreference = 'Stop'
if (-not [Environment]::Is64BitProcess) { throw 'Run the Beamer installer in 64-bit PowerShell.' }

# Over SSH there is nobody to press Enter and no desktop to open a window on: Read-Host fails on
# the null stdin, and a Start-Process lands Beamer in session 0, where it is an invisible,
# tray-less receiver that also holds the SSH pipe open so the install never returns.
$Interactive = [Environment]::UserInteractive -and -not $env:SSH_CLIENT

trap {
    Write-Host $_ -ForegroundColor Red
    if ($Interactive) { Read-Host 'Press Enter to close' }
    break
}

$PowerShellPath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$MaintenanceLauncher = Join-Path $PSScriptRoot 'Invoke-InstallMaintenance.ps1'
& $PowerShellPath -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $MaintenanceLauncher -CheckIdentityOnly
if ($LASTEXITCODE -ne 0) { throw 'The installer must run for the signed-in user.' }

. "$PSScriptRoot\Get-InstallDirectory.ps1"
$InstallDir = Get-BeamerInstallDirectory
$ExeDestination = Join-Path $InstallDir 'Beamer.exe'

. "$PSScriptRoot/../tools/fast_beta_windows_tests.ps1"
. "$PSScriptRoot/../tools/run_folder.ps1"
$BuildScope = Get-BeamerInstallBuildScope -Source (Split-Path -Parent $PSScriptRoot) -ModulesFile $ModulesFile -Since $Since
if ($BuildScope.Reason) { Write-Host "Falling back to core-flow tests: $($BuildScope.Reason)." }
$BuildParameters = $BuildScope.Parameters
& "$PSScriptRoot\build_win_app.ps1" @BuildParameters | Tee-Object -Variable BuildOutput | Out-Host
$BuildFolder = Resolve-BeamerBuildFolder -Path (Get-BeamerPrintedBuildFolder $BuildOutput) -Kind app
$BuildDist = Join-Path $BuildFolder 'dist'
$ExeSource = Join-Path $BuildDist 'Beamer.exe'
if (-not (Test-Path $ExeSource)) { throw 'The Windows build did not produce Beamer.exe' }
if (-not (Test-Path "$BuildDist\BeamerDropHelper.exe")) { throw 'The Windows build did not produce BeamerDropHelper.exe' }

New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
$InstalledProcesses = @(Get-Process 'Beamer' -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $ExeDestination })
$InstalledProcesses | Stop-Process -Force
$InstalledProcesses | Wait-Process -Timeout 10 -ErrorAction SilentlyContinue
# The exe can stay locked for a moment after the process has gone: the copy can fail with
# "being used by another process" straight after Wait-Process returns, and succeed on a rerun.
for ($attempt = 1; ; $attempt++) {
    try {
        Copy-Item -Path $ExeSource -Destination $ExeDestination -Force -ErrorAction Stop
        break
    } catch [System.IO.IOException] {
        if ($attempt -ge 10) { throw }
        Start-Sleep -Milliseconds 500
    }
}

$Shell = New-Object -ComObject WScript.Shell
Copy-Item -LiteralPath "$BuildDist\BeamerDropHelper.exe" -Destination $InstallDir -Force
$BeamToSource = Join-Path $BuildDist 'BeamerShell.dll'
$BeamToHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $BeamToSource).Hash.ToLowerInvariant()
$BeamToName = "BeamerShell-$BeamToHash.dll"
$BeamToDestination = Join-Path $InstallDir $BeamToName
if (-not (Test-Path -LiteralPath $BeamToDestination)) {
    Copy-Item -LiteralPath $BeamToSource -Destination $BeamToDestination
}
$BeamToClass = 'HKCU:\Software\Classes\CLSID\{6AA7C967-4055-4387-B65E-21E0543C174E}'
New-Item -Path "$BeamToClass\InprocServer32" -Force | Out-Null
Set-Item -Path $BeamToClass -Value 'Beamer Beam to'
Set-Item -Path "$BeamToClass\InprocServer32" -Value $BeamToDestination
New-ItemProperty -Path "$BeamToClass\InprocServer32" -Name ThreadingModel -Value Apartment -PropertyType String -Force | Out-Null
$BeamToHandler = 'HKCU:\Software\Classes\AllFilesystemObjects\shellex\ContextMenuHandlers\Beamer.BeamTo'
New-Item -Path $BeamToHandler -Force | Out-Null
Set-Item -Path $BeamToHandler -Value '{6AA7C967-4055-4387-B65E-21E0543C174E}'
if (-not ('Beamer.BeamToShell' -as [type])) {
    Add-Type -Namespace Beamer -Name BeamToShell -MemberDefinition '[System.Runtime.InteropServices.DllImport("shell32.dll")] public static extern void SHChangeNotify(int eventId, uint flags, System.IntPtr item1, System.IntPtr item2);'
}
[Beamer.BeamToShell]::SHChangeNotify(0x08000000, 0, [IntPtr]::Zero, [IntPtr]::Zero)
Get-ChildItem -LiteralPath $InstallDir -Filter 'BeamerShell-*.dll' -File | Where-Object Name -ne $BeamToName | ForEach-Object {
    try { Remove-Item -LiteralPath $_.FullName -ErrorAction Stop } catch {
        Write-Host "Retained loaded Beam to extension: $($_.TargetObject)"
    }
}
$StartMenuPath = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Beamer.lnk'
$StartMenuShortcut = $Shell.CreateShortcut($StartMenuPath)
$StartMenuShortcut.TargetPath = $ExeDestination
$StartMenuShortcut.Arguments = '--task-start'
$StartMenuShortcut.WorkingDirectory = $InstallDir
$StartMenuShortcut.Description = 'Beamer Windows Receiver'
$StartMenuShortcut.Save()

# No installer writes a desktop shortcut; delete any this or an older install left.
Remove-Item -Path (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Beamer.lnk') -Force -ErrorAction SilentlyContinue

# Remove pre-task startup entries so there is only one starter.
$StartupPath = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup\Beamer.lnk'
Remove-Item -Path $StartupPath -Force -ErrorAction SilentlyContinue

# Defensively remove a legacy Run-key entry too, in case an older install used one instead.
Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'Beamer' -ErrorAction SilentlyContinue

& $PowerShellPath -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $MaintenanceLauncher -ExePath $ExeDestination
if ($LASTEXITCODE -eq 1223) { throw 'Beamer was installed. You cancelled the permission request.' }
if ($LASTEXITCODE -ne 0) {
    $LogPath = Join-Path $PSScriptRoot 'install-maintenance.log'
    $detail = Get-Content -LiteralPath $LogPath -Raw -Encoding UTF8 -ErrorAction SilentlyContinue
    throw "Beamer was installed, but administrator maintenance did not complete. $detail`nMaintenance log: $LogPath"
}

if ($Interactive) {
    Write-Host "Beamer installed at $ExeDestination" -ForegroundColor Green
    Read-Host 'Press Enter to close'
} else {
    Write-Host "Beamer installed at $ExeDestination and not started; start it at the PC." -ForegroundColor Green
}
