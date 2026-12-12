param(
    [Parameter(Mandatory=$true)][string]$Installer,
    [Parameter(Mandatory=$true)][string]$ExpectedSha256,
    [Parameter(Mandatory=$true)][string]$ExpectedExeSha256,
    [Parameter(Mandatory=$true)][string]$BackupDirectory,
    [int]$OwnerProcessId = 0,
    [string]$OwnerStartedUtc = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../win_app/Get-InstallDirectory.ps1')
$appDirectory = Get-BeamerInstallDirectory
$installedExe = Join-Path $appDirectory 'Beamer.exe'
if (!(Test-Path -LiteralPath $Installer)) { throw 'Candidate installer is missing' }
if ((Get-FileHash -LiteralPath $Installer -Algorithm SHA256).Hash -ne $ExpectedSha256) {
    throw 'Candidate installer checksum differs from the verified artefact'
}
if (Test-Path -LiteralPath $BackupDirectory) { throw 'Backup destination already exists' }
New-Item -ItemType Directory -Path $BackupDirectory | Out-Null
$running = @(Get-Process Beamer -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $installedExe })
if ($running.Count) {
    if ($OwnerProcessId -le 1 -or !$OwnerStartedUtc) { throw 'Running Beamer ownership is unknown; leaving it running' }
    $owner = Get-Process -Id $OwnerProcessId -ErrorAction Stop
    if ($owner.StartTime.ToUniversalTime().ToString('o') -ne $OwnerStartedUtc) { throw 'Owner process birth differs' }
    function Test-Descendant([int]$ChildId) {
        $seen = @{}
        while ($ChildId -gt 1 -and !$seen.ContainsKey($ChildId)) {
            if ($ChildId -eq $OwnerProcessId) { return $true }
            $seen[$ChildId] = $true
            $row = Get-CimInstance Win32_Process -Filter "ProcessId=$ChildId"
            if (!$row) { return $false }
            $ChildId = [int]$row.ParentProcessId
        }
        return $false
    }
    if (!(Test-Descendant $PID)) { throw 'Installer is outside the supplied owner process' }
    foreach ($target in $running) {
        if (!(Test-Descendant $target.Id)) { throw 'Beamer is outside this job; leaving it running' }
    }
    foreach ($target in $running) {
        $quit = Start-Process -FilePath $installedExe -ArgumentList @('--quit', '--quit-pid', $target.Id) -WindowStyle Hidden -Wait -PassThru
        if ($quit.ExitCode -ne 0) { throw 'Installed Beamer did not accept a supported quit request' }
        if (!$target.WaitForExit(10000)) { throw 'Beamer did not finish closing; leaving it running' }
    }
}
if (@(Get-Process Beamer -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $installedExe }).Count -ne 0) { throw 'Beamer is still running' }
# Keep recovery executable copies out of Windows search and application inventories.
Add-Type -AssemblyName System.IO.Compression.FileSystem
$archivePath = Join-Path $BackupDirectory 'Beamer.zip'
[System.IO.Compression.ZipFile]::CreateFromDirectory($appDirectory, $archivePath)
$archive = [System.IO.Compression.ZipFile]::OpenRead($archivePath)
try {
    if ($null -eq $archive.GetEntry('Beamer.exe')) { throw 'Backup archive has no Beamer executable' }
} finally { $archive.Dispose() }
$installLog = Join-Path $BackupDirectory 'install.log'
$arguments = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/NORESTARTAPPLICATIONS', '/TASKS=""', "/DIR=`"$appDirectory`"", "/LOG=`"$installLog`"")
$process = Start-Process -FilePath $Installer -ArgumentList $arguments -WindowStyle Hidden -Wait -PassThru
if ($process.ExitCode -ne 0) { throw "Candidate installation failed: $($process.ExitCode)" }
if ((Get-FileHash -LiteralPath $installedExe -Algorithm SHA256).Hash -ne $ExpectedExeSha256) {
    throw 'Installed executable differs from the verified candidate'
}
$startMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Beamer.lnk'
if (!(Test-Path -LiteralPath $startMenu)) { throw 'Start Menu entry is missing' }
foreach ($desktop in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('CommonDesktopDirectory'))) {
    if ([string]::IsNullOrWhiteSpace($desktop)) { continue }
    if (Test-Path (Join-Path $desktop 'Beamer.lnk')) { throw 'Unexpected desktop shortcut' }
}
if (@(Get-Process Beamer -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $installedExe }).Count -ne 0) { throw 'Installer opened Beamer' }
Write-Output "INSTALLED $((Get-Item -LiteralPath $installedExe).VersionInfo.ProductVersion); app stopped; backup $BackupDirectory"
