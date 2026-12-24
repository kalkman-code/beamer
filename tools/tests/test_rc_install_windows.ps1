$ErrorActionPreference = 'Stop'
$fixture = Join-Path $PSScriptRoot '../../renders/rc-windows-fixtures'
$fixture = Join-Path $fixture ([guid]::NewGuid().ToString('N'))
$fixture = [IO.Path]::GetFullPath($fixture)
New-Item -ItemType Directory -Path $fixture -Force | Out-Null
$env:LOCALAPPDATA = Join-Path $fixture 'local'
$env:APPDATA = Join-Path $fixture 'roaming'
$env:BEAMER_RUN_ROOT = Join-Path $fixture 'runs'
$app = Join-Path $env:LOCALAPPDATA 'Beamer'
$menu = Join-Path $env:APPDATA 'Microsoft/Windows/Start Menu/Programs'
New-Item -ItemType Directory -Path $app,$menu -Force | Out-Null
[IO.File]::WriteAllText((Join-Path $app 'Beamer.exe'), 'synthetic installed executable; never run')
[IO.File]::WriteAllText((Join-Path $app '.hidden'), 'hidden settings state')
[IO.File]::WriteAllText((Join-Path $menu 'Beamer.lnk'), 'synthetic shortcut')
$installer = Join-Path $fixture 'setup.exe'
[IO.File]::WriteAllText($installer, 'synthetic installer; never run')
$global:D09InstallArguments = @()
$global:D09Running = $true
$global:D09RegisteredLocation = $app
$global:D09OtherRegisteredLocation = $null
$global:D09ExitCode = 0
$helperDirectory = Join-Path $fixture 'tools'
$resolverDirectory = Join-Path $fixture 'win_app'
New-Item -ItemType Directory -Path $helperDirectory,$resolverDirectory | Out-Null
$helper = Join-Path $helperDirectory 'rc_install_windows.ps1'
Copy-Item -LiteralPath (Join-Path $PSScriptRoot '../rc_install_windows.ps1') -Destination $helper
Copy-Item -LiteralPath (Join-Path $PSScriptRoot '../run_folder.ps1') -Destination $helperDirectory
$resolver = Get-Content -LiteralPath (Join-Path $PSScriptRoot '../../win_app/Get-InstallDirectory.ps1') -Raw
$resolver += @'

function Get-BeamerRegisteredDirectory {
    param($Hive,$View)
    if ($Hive -eq 'CurrentUser') { return $global:D09RegisteredLocation }
    return $global:D09OtherRegisteredLocation
}
'@
[IO.File]::WriteAllText((Join-Path $resolverDirectory 'Get-InstallDirectory.ps1'), $resolver)
function Get-ScheduledTask { @() }
function Get-Process {
    param($Name,$Id,$ErrorAction)
    if ($Id -eq 101) { return [pscustomobject]@{Id=101; StartTime=[datetime]'2026-11-14T00:00:00Z'} }
    if ($global:D09Running) {
        $process = [pscustomobject]@{ Id = 102; Path = (Join-Path $app 'Beamer.exe') }
        $process | Add-Member -MemberType ScriptMethod -Name WaitForExit -Value { param($Timeout) return $true }
        $process
    }
}
function Get-CimInstance {
    param($ClassName,$Filter)
    if ($Filter -notin @("ProcessId=$PID", 'ProcessId=102')) { throw 'Unexpected ancestry probe' }
    [pscustomobject]@{ParentProcessId=101}
}
function Stop-ScheduledTask { throw 'Unexpected scheduled task mutation' }
function Stop-Process {
    [CmdletBinding()]
    param([Parameter(ValueFromPipeline=$true)]$InputObject,[switch]$Force,[switch]$PassThru)
    process { throw 'Process signals are forbidden' }
}
function Start-Process {
    param($FilePath,$ArgumentList,$WindowStyle,[switch]$Wait,[switch]$PassThru)
    if ($FilePath -eq (Join-Path $app 'Beamer.exe')) {
        if (($ArgumentList -join ' ') -ne '--quit --quit-pid 102') { throw 'Quit was not pinned to the owned instance' }
        $global:D09Running = $false
        return [pscustomobject]@{ExitCode=0}
    }
    $global:D09InstallArguments = $ArgumentList
    if ($global:D09Running) { throw 'Installation began before shutdown' }
    [pscustomobject]@{ ExitCode = $global:D09ExitCode }
}
function Get-RunFolders { @(Get-ChildItem -LiteralPath $env:BEAMER_RUN_ROOT -Directory -ErrorAction SilentlyContinue) }
function Get-RunStatus($Folder) { (Get-Content -LiteralPath (Join-Path $Folder.FullName 'job-status.md') -Raw).Trim() }
if ((Get-Command $helper).Parameters.ContainsKey('BackupDirectory')) { throw 'The backup parameter is back' }
try {
    & $helper -Installer $installer -ExpectedSha256 (Get-FileHash $installer).Hash `
        -ExpectedExeSha256 (Get-FileHash (Join-Path $app 'Beamer.exe')).Hash
    throw 'Unknown ownership accepted'
} catch {
    if ($_.Exception.Message -notlike '*ownership is unknown*') { throw }
}
if (!$global:D09Running) { throw 'Unknown instance was stopped' }
if ($global:D09InstallArguments.Count) { throw 'The installer ran beside an unknown instance' }
$refusedRuns = @(Get-RunFolders)
if ($refusedRuns.Count -ne 1 -or (Get-RunStatus $refusedRuns[0]) -ne 'FAILED') { throw 'The refused install was not recorded' }
& $helper -Installer $installer `
    -ExpectedSha256 (Get-FileHash $installer).Hash `
    -ExpectedExeSha256 (Get-FileHash (Join-Path $app 'Beamer.exe')).Hash `
    -OwnerProcessId 101 -OwnerStartedUtc ([datetime]'2026-11-14T00:00:00Z').ToUniversalTime().ToString('o')
$installRuns = @(Get-RunFolders | Where-Object FullName -ne $refusedRuns[0].FullName)
if ($installRuns.Count -ne 1 -or (Get-RunStatus $installRuns[0]) -ne 'DONE') { throw 'The install was not recorded' }
if ($global:D09InstallArguments -notcontains ('/LOG="' + (Join-Path $installRuns[0].FullName 'install.log') + '"')) { throw 'The install log is outside the run folder' }
if (@(Get-ChildItem -LiteralPath $env:BEAMER_RUN_ROOT -Recurse -File | Where-Object Name -ne 'job-status.md').Count) { throw 'A copy of the old Beamer was kept' }
if ($global:D09InstallArguments -notcontains ('/DIR="' + $app + '"')) { throw 'Installer destination is not pinned to verification destination' }
if ([IO.File]::ReadAllText((Join-Path $app '.hidden')) -ne 'hidden settings state') { throw 'Settings beside the app were touched' }
$global:D09ExitCode = 5
$failed = $false
try {
    & $helper -Installer $installer -ExpectedSha256 (Get-FileHash $installer).Hash `
        -ExpectedExeSha256 (Get-FileHash (Join-Path $app 'Beamer.exe')).Hash
} catch {
    if ($_.Exception.Message -notlike 'Candidate installation failed: 5; log *install.log') { throw }
    $failed = $true
}
if (!$failed -or @(Get-RunFolders | Where-Object { (Get-RunStatus $_) -eq 'FAILED' }).Count -ne 2) { throw 'A failed install was not reported' }
$global:D09ExitCode = 0
$global:D09OtherRegisteredLocation = Join-Path $fixture 'other-install'
$runsBefore = (Get-RunFolders).Count
$refused = $false
try {
    & $helper -Installer $installer `
        -ExpectedSha256 (Get-FileHash $installer).Hash `
        -ExpectedExeSha256 (Get-FileHash (Join-Path $app 'Beamer.exe')).Hash
} catch {
    if ($_.Exception.Message -notlike '*Multiple Beamer installation directories*') { throw }
    $refused = $true
}
if (!$refused -or (Get-RunFolders).Count -ne $runsBefore) { throw 'Conflicting registered destination was not refused before mutation' }
Write-Output 'PASS conflicting registered installation refuses before anything is written'
Write-Output 'PASS Windows RC install keeps no backup, logs to its run folder and quits only an owned Beamer; no executable ran'
