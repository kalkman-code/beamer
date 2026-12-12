$ErrorActionPreference = 'Stop'
$fixture = Join-Path $PSScriptRoot '../../renders/rc-windows-fixtures'
$fixture = Join-Path $fixture ([guid]::NewGuid().ToString('N'))
$fixture = [IO.Path]::GetFullPath($fixture)
New-Item -ItemType Directory -Path $fixture -Force | Out-Null
$env:LOCALAPPDATA = Join-Path $fixture 'local'
$env:APPDATA = Join-Path $fixture 'roaming'
$app = Join-Path $env:LOCALAPPDATA 'Beamer'
$menu = Join-Path $env:APPDATA 'Microsoft/Windows/Start Menu/Programs'
New-Item -ItemType Directory -Path $app,$menu -Force | Out-Null
[IO.File]::WriteAllText((Join-Path $app 'Beamer.exe'), 'synthetic installed executable; never run')
[IO.File]::WriteAllText((Join-Path $app '.hidden'), 'hidden rollback state')
[IO.File]::WriteAllText((Join-Path $menu 'Beamer.lnk'), 'synthetic shortcut')
$installer = Join-Path $fixture 'setup.exe'
[IO.File]::WriteAllText($installer, 'synthetic installer; never run')
$backup = Join-Path $fixture 'backup'
$global:D09InstallArguments = @()
$global:D09Running = $true
$global:D09RegisteredLocation = $app
$global:D09OtherRegisteredLocation = $null
$helperDirectory = Join-Path $fixture 'tools'
$resolverDirectory = Join-Path $fixture 'win_app'
New-Item -ItemType Directory -Path $helperDirectory,$resolverDirectory | Out-Null
$helper = Join-Path $helperDirectory 'rc_install_windows.ps1'
Copy-Item -LiteralPath (Join-Path $PSScriptRoot '../rc_install_windows.ps1') -Destination $helper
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
        if (Test-Path -LiteralPath (Join-Path $backup 'Beamer.zip')) { throw 'Backup began before shutdown' }
        $global:D09Running = $false
        return [pscustomobject]@{ExitCode=0}
    }
    $global:D09InstallArguments = $ArgumentList
    if (!(Test-Path -LiteralPath (Join-Path $backup 'Beamer.zip'))) { throw 'Archive missing before installation' }
    [pscustomobject]@{ ExitCode = 0 }
}
$unknown = Join-Path $fixture 'unknown-owner'
try {
    & $helper -Installer $installer -ExpectedSha256 (Get-FileHash $installer).Hash `
        -ExpectedExeSha256 (Get-FileHash (Join-Path $app 'Beamer.exe')).Hash -BackupDirectory $unknown
    throw 'Unknown ownership accepted'
} catch {
    if ($_.Exception.Message -notlike '*ownership is unknown*') { throw }
}
if (!$global:D09Running) { throw 'Unknown instance was stopped' }
& $helper -Installer $installer `
    -ExpectedSha256 (Get-FileHash $installer).Hash `
    -ExpectedExeSha256 (Get-FileHash (Join-Path $app 'Beamer.exe')).Hash -BackupDirectory $backup `
    -OwnerProcessId 101 -OwnerStartedUtc ([datetime]'2026-11-14T00:00:00Z').ToUniversalTime().ToString('o')
if (Test-Path -LiteralPath (Join-Path $backup 'Beamer')) { throw 'Loose executable backup retained' }
if ($global:D09InstallArguments -notcontains ('/DIR="' + $app + '"')) { throw 'Installer destination is not pinned to verification destination' }
$zip = [IO.Compression.ZipFile]::OpenRead((Join-Path $backup 'Beamer.zip'))
try {
    if ($zip.Entries.FullName -notcontains 'Beamer.exe') { throw 'Executable missing from archive' }
    if ($zip.Entries.FullName -notcontains '.hidden') { throw 'Hidden backup state was lost' }
} finally { $zip.Dispose() }
$global:D09OtherRegisteredLocation = Join-Path $fixture 'other-install'
$refusedBackup = Join-Path $fixture 'refused-backup'
$refused = $false
try {
    & $helper -Installer $installer `
        -ExpectedSha256 (Get-FileHash $installer).Hash `
        -ExpectedExeSha256 (Get-FileHash (Join-Path $app 'Beamer.exe')).Hash -BackupDirectory $refusedBackup
} catch {
    if ($_.Exception.Message -notlike '*Multiple Beamer installation directories*') { throw }
    $refused = $true
}
if (!$refused -or (Test-Path -LiteralPath $refusedBackup)) { throw 'Conflicting registered destination was not refused before mutation' }
Write-Output 'PASS conflicting registered installation refuses before backup or install'
Write-Output 'PASS Windows RC backup is an archive including hidden state; install and verification destinations agree; no executable ran'
