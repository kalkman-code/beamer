[CmdletBinding()]
param([string]$ExePath, [switch]$CheckIdentityOnly, [string]$UserSid, [switch]$Remove)

$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSEdition -ne 'Core') {
    $env:PSModulePath = "$PSHOME\Modules"
    $env:PATH = [Environment]::SystemDirectory + ';' + [Environment]::GetFolderPath('Windows')
}

$script:BeamerIdentityMessages = @{
    'other-account' = 'Setup is running as a different Windows account from the person signed in at this screen. Close Setup and start it again normally from the signed-in person''s own desktop; do not choose "Run as administrator". When Windows asks, an administrator can type their own name and password.'
    'no-desktop' = 'Setup cannot find the Windows desktop of the person signed in, so it cannot tell who Beamer is for. Sign in to Windows at this computer and run Setup from that desktop. No files were changed.'
    'several' = 'More than one Windows account has windows open in this session, so Setup cannot tell who Beamer is for. Close the other account''s windows or restart the computer, then run Setup again from your own desktop. No files were changed.'
    'remote' = 'Setup is running in a Remote Desktop session and needs a different administrator account, so it cannot confirm who Beamer is for. Run Setup at the computer itself, signed in as the person who will use Beamer; an administrator can type their name and password when Windows asks. No files were changed.'
}

function Get-BeamerIdentityProblem {
    param(
        [string]$SelfSid, [string]$TargetSid, [bool]$Elevated, [bool]$CanElevateAsSelf,
        [bool]$Remote, [object[]]$ExplorerOwners
    )
    if (-not $TargetSid) { $TargetSid = $SelfSid }
    $owners = @($ExplorerOwners)
    $crossAccount = ($TargetSid -ne $SelfSid) -or (-not $Elevated -and -not $CanElevateAsSelf)
    if (-not $crossAccount) {
        foreach ($owner in $owners) {
            if (-not $owner -or $owner -ne $SelfSid) { return 'other-account' }
        }
        return $null
    }
    if ($Remote) { return 'remote' }
    if ($owners.Count -eq 0) { return 'no-desktop' }
    $distinct = @($owners | ForEach-Object { if ($_) { [string]$_ } else { '?' } } | Sort-Object -Unique)
    if ($distinct.Count -ne 1 -or $distinct[0] -eq '?') { return 'several' }
    if ($distinct[0] -ne $TargetSid) { return 'other-account' }
    return $null
}

function Get-BeamerIdentityFacts {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    $elevated = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    $denyOnly = 'http://schemas.microsoft.com/ws/2008/06/identity/claims/denyonlysid'
    $canElevate = $elevated -or [bool](@($identity.Claims | Where-Object { $_.Type -eq $denyOnly -and $_.Value -eq 'S-1-5-32-544' }).Count)
    $remote = $true
    try {
        Add-Type -AssemblyName System.Windows.Forms
        $remote = [bool][System.Windows.Forms.SystemInformation]::TerminalServerSession
    } catch { $remote = $true }
    $sessionId = (Get-Process -Id $PID).SessionId
    $owners = @(foreach ($shell in @(Get-CimInstance -ClassName Win32_Process -Filter "Name='explorer.exe' AND SessionId=$sessionId" -ErrorAction Stop)) {
        $owner = $null
        try { $owner = Invoke-CimMethod -InputObject $shell -MethodName GetOwnerSid -ErrorAction Stop } catch { $owner = $null }
        if ($null -ne $owner -and $owner.ReturnValue -eq 0 -and $owner.Sid) { [string]$owner.Sid } else { $null }
    })
    [pscustomobject]@{
        SelfSid = $identity.User.Value; Elevated = $elevated; CanElevateAsSelf = $canElevate
        Remote = $remote; ExplorerOwners = $owners
    }
}

function Assert-BeamerSignedInUser([string]$TargetSid) {
    $facts = Get-BeamerIdentityFacts
    if ($TargetSid -and $TargetSid -cnotmatch '^S-1-[0-9]+(-[0-9]+)+$') { throw 'Invalid user SID.' }
    $problem = Get-BeamerIdentityProblem -SelfSid $facts.SelfSid -TargetSid $TargetSid -Elevated $facts.Elevated `
        -CanElevateAsSelf $facts.CanElevateAsSelf -Remote $facts.Remote -ExplorerOwners $facts.ExplorerOwners
    if ($problem) { throw [InvalidOperationException]::new($script:BeamerIdentityMessages[$problem]) }
    return $facts
}

if ($MyInvocation.InvocationName -eq '.') { return }

$LogPath = Join-Path $PSScriptRoot 'install-maintenance.log'
try {
    if ($CheckIdentityOnly) {
        try {
            $facts = Assert-BeamerSignedInUser -TargetSid $UserSid
        } catch [InvalidOperationException] {
            [Console]::Out.WriteLine($_.Exception.Message)
            exit 2
        }
        [Console]::Out.WriteLine($(if ($UserSid) { $UserSid } else { $facts.SelfSid }))
        exit 0
    }
    Remove-Item -LiteralPath $LogPath -Force -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $LogPath) { throw 'Could not clear the previous maintenance log.' }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    $UserSid = $identity.User.Value
    $IsElevated = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($IsElevated) { Assert-BeamerSignedInUser | Out-Null }
    $MaintenancePath = Join-Path $PSScriptRoot 'Install-Maintenance.ps1'
    $PowerShellPath = Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\powershell.exe'
    # -File passes literal arguments, including apostrophes and shell metacharacters in profile paths.
    # These paths end in fixed filenames, so Windows command-line quoting cannot swallow a closing quote.
    if ($ExePath.Contains('"') -or $MaintenancePath.Contains('"')) { throw 'Invalid installer path.' }
    $arguments = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -ExePath "{1}" -UserSid "{2}"' -f $MaintenancePath, $ExePath, $UserSid
    if ($Remove) { $arguments += ' -Remove' }
    $System32 = [Environment]::SystemDirectory
    if ($IsElevated) {
        $process = Start-Process -FilePath $PowerShellPath -ArgumentList $arguments -WorkingDirectory $System32 -WindowStyle Hidden -Wait -PassThru
    } else {
        $process = Start-Process -FilePath $PowerShellPath -ArgumentList $arguments -WorkingDirectory $System32 -Verb RunAs -WindowStyle Hidden -Wait -PassThru
    }
    if ($process.ExitCode -ne 0) { throw "Installer maintenance failed (exit code $($process.ExitCode))." }
    exit 0
} catch {
    $failure = $_
    $exception = $failure.Exception
    $exitCode = 1
    while ($null -ne $exception) {
        if ($exception -is [ComponentModel.Win32Exception] -and $exception.NativeErrorCode -eq 1223) {
            $exitCode = 1223
            break
        }
        $exception = $exception.InnerException
    }
    $detail = if ($exitCode -eq 1223) { 'You cancelled the permission request.' } else { $failure | Out-String }
    if (-not $CheckIdentityOnly) {
        try { Add-Content -LiteralPath $LogPath -Value $detail -Encoding UTF8 } catch {
            Write-Warning "Could not write the maintenance log: $_"
        }
    }
    Write-Error $detail -ErrorAction Continue
    exit $exitCode
}
