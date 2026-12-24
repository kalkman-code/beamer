[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)][ValidateSet('Prepare', 'Install', 'Approve', 'Revoke', 'Stop', 'Disable', 'Remove', 'Status')][string]$Action,
    [string]$SettingsPath,
    [string[]]$PeerIds,
    [switch]$KeepOff
)

if ([Environment]::Is64BitOperatingSystem -and -not [Environment]::Is64BitProcess) {
    $forwarded = @(foreach ($name in $PSBoundParameters.Keys) {
        if ($PSBoundParameters[$name] -isnot [switch]) { "-$name"; $PSBoundParameters[$name] }
        elseif ($PSBoundParameters[$name]) { "-$name" }
    })
    & ([Environment]::GetFolderPath('Windows') + '\Sysnative\WindowsPowerShell\v1.0\powershell.exe') `
        -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $PSCommandPath @forwarded
    exit $LASTEXITCODE
}

$ErrorActionPreference = 'Stop'
# Setup started from PowerShell 7 passes on its PSModulePath, and Windows PowerShell 5.1 then fails
# to autoload Get-Acl and Set-Acl from PowerShell 7's Security module, so Prepare stopped every
# secure desktop install. Only the system modules: this runs elevated, so no user module path.
if ($PSVersionTable.PSEdition -ne 'Core') {
    $env:PSModulePath = "$PSHOME\Modules"
    $env:PATH = [Environment]::SystemDirectory + ';' + [Environment]::GetFolderPath('Windows')
}
$ServiceName = 'BeamerSecureDesktop'
$RuleName = 'Beamer Secure Desktop (TCP-In)'
$InstallDir = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'Beamer Secure Desktop'
$StateDir = Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'BeamerSecureDesktop'
$Executable = Join-Path $InstallDir 'BeamerSecure.exe'
$GrantFile = Join-Path $StateDir 'grants.dat'
$PreparedFile = Join-Path $StateDir 'prepared-start-type.txt'
$ApprovedKey = 'HKLM:\SOFTWARE\Beamer\SecureDesktop'
$UnfinishedValue = 'UnfinishedStartType'
$KeyScheme = 2

function Assert-PlainPath([string]$Path) {
    $part = [IO.Path]::GetFullPath($Path)
    while ($part) {
        if (Test-Path -LiteralPath $part) {
            if ((Get-Item -Force -LiteralPath $part).Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw 'Secure desktop refuses reparse points in managed paths'
            }
        }
        $part = [IO.Path]::GetDirectoryName($part)
    }
}

function Set-ProtectedDirectory([string]$Path) {
    Assert-PlainPath $Path
    $admin = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
    $system = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetOwner($admin)
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in @($admin, $system)) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            $sid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
    }
    if (Test-Path -LiteralPath $Path) {
        $owner = (Get-Acl -LiteralPath $Path).GetOwner([Security.Principal.SecurityIdentifier]).Value
        if ($owner -notin @($admin.Value, $system.Value)) { throw 'Secure state was pre-created by another account' }
    } else {
        # Created with its protected ACL in one step: a failure leaves no folder that inherits
        # write access for Users, which every later Prepare would refuse.
        [IO.Directory]::CreateDirectory($Path, $acl) | Out-Null
    }
    Set-Acl -LiteralPath $Path -AclObject $acl
}

function Assert-ProtectedTree([string]$Path, [switch]$Confidential) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $items = @((Get-Item -Force -LiteralPath $Path)) + @(Get-ChildItem -Force -LiteralPath $Path -Recurse)
    foreach ($item in $items) {
        Assert-PlainPath $item.FullName
        $acl = Get-Acl -LiteralPath $item.FullName
        if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin @('S-1-5-18', 'S-1-5-32-544')) {
            throw 'Secure desktop refuses a user-owned installation or state file'
        }
        foreach ($rule in $acl.Access) {
            $sid = $rule.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value
            if ($rule.AccessControlType -eq 'Allow' -and $sid -notin @('S-1-5-18', 'S-1-5-32-544')) {
                if ($Confidential -and [int64]$rule.FileSystemRights -ne 0) {
                    throw 'Secure desktop refuses state readable or writable by another account'
                }
                if ([int64]$rule.FileSystemRights -band 0x500D0156) {
                    throw 'Secure desktop refuses an installation or state file writable by another account'
                }
            }
        }
    }
}

function Set-ProtectedFile([string]$Path) {
    Assert-PlainPath $Path
    $admin = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
    $system = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
    $acl = [Security.AccessControl.FileSecurity]::new()
    $acl.SetOwner($admin)
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in @($admin, $system)) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            $sid, 'FullControl', 'None', 'None', 'Allow'))
    }
    Set-Acl -LiteralPath $Path -AclObject $acl
}

function Set-ProtectedInstallOwners([string]$Path) {
    # Domain GPO (NoDefaultAdminOwner = 1) makes files written by an elevated installer owned by
    # the administrator's own SID instead of BUILTIN\Administrators. Inside an installation folder
    # that Prepare already locked to SYSTEM and Administrators, normalise only items owned by the
    # current elevated administrator; any other user's file is left untouched so Assert-ProtectedTree
    # still rejects it.
    if (-not (Test-Path -LiteralPath $Path)) { return }
    Assert-PlainPath $Path
    $rootAcl = Get-Acl -LiteralPath $Path
    if ($rootAcl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin @('S-1-5-18', 'S-1-5-32-544')) { return }
    foreach ($rule in $rootAcl.Access) {
        $sid = $rule.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value
        if ($rule.AccessControlType -eq 'Allow' -and $sid -notin @('S-1-5-18', 'S-1-5-32-544') -and
            ([int64]$rule.FileSystemRights -band 0x500D0156)) { return }
    }
    $selfSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $admin = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
    foreach ($item in @(Get-ChildItem -Force -LiteralPath $Path -Recurse)) {
        Assert-PlainPath $item.FullName
        $itemAcl = Get-Acl -LiteralPath $item.FullName
        if ($itemAcl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ceq $selfSid) {
            $itemAcl.SetOwner($admin)
            Set-Acl -LiteralPath $item.FullName -AclObject $itemAcl
        }
    }
}

function Stop-OwnedService {
    $service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if ($service) {
        Stop-Service -Name $ServiceName -ErrorAction Stop
        $service.WaitForStatus('Stopped', [TimeSpan]::FromSeconds(15))
        Set-Service -Name $ServiceName -StartupType Disabled
    }
}

function Remove-InstalledFiles([string]$Path) {
    for ($attempt = 0; $attempt -lt 20 -and (Test-Path -LiteralPath $Path); $attempt++) {
        if ($attempt) { Start-Sleep -Milliseconds 250 }
        Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $Path) { throw 'Secure desktop files are still in use' }
}

function Invoke-Sc([string[]]$Arguments) {
    & ([Environment]::SystemDirectory + '\sc.exe') @Arguments | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Secure desktop service configuration failed' }
}

function Get-GrantRuntimeState {
    $service = Get-Service -Name $ServiceName
    return @{
        StartType = [string]$service.StartType
        Running = $service.Status -eq 'Running'
        Firewall = @((Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue) |
            Where-Object { [string]$_.Enabled -eq 'True' }).Count -gt 0
        Hash = if (Test-Path -LiteralPath $GrantFile) { (Get-FileHash -LiteralPath $GrantFile -Algorithm SHA256).Hash } else { $null }
        Approved = (Get-ItemProperty -LiteralPath $ApprovedKey -Name ApprovedPeers -ErrorAction SilentlyContinue).ApprovedPeers
    }
}

function Set-ApprovalRecord([string]$Name, [string[]]$Values) {
    $Values = @($Values | Where-Object { $_ })
    if ($Values.Count) {
        if (-not (Test-Path -LiteralPath $ApprovedKey)) { New-Item -Path $ApprovedKey -Force | Out-Null }
        New-ItemProperty -Path $ApprovedKey -Name $Name -PropertyType MultiString -Value $Values -Force | Out-Null
    } else {
        Remove-ItemProperty -Path $ApprovedKey -Name $Name -ErrorAction SilentlyContinue
    }
}

function Remove-ReapprovalRecord([string[]]$Ids) {
    $waiting = @((Get-ItemProperty -LiteralPath $ApprovedKey -Name ReapprovePeers -ErrorAction SilentlyContinue).ReapprovePeers)
    Set-ApprovalRecord 'ReapprovePeers' @($waiting | Where-Object { $_ -and $_ -cnotin $Ids })
}

function Clear-OldGrants {
    $result = & $Executable --retire
    if ($LASTEXITCODE -ne 0) { throw 'Secure desktop could not check its approvals' }
    $result = $result | ConvertFrom-Json
    $kept = @($result.kept)
    if (-not $kept.Count) {
        $before = @($result.retired) + @((Get-ItemProperty -LiteralPath $ApprovedKey -Name ReapprovePeers -ErrorAction SilentlyContinue).ReapprovePeers) |
            Where-Object { $_ } | Select-Object -Unique
        Set-ApprovalRecord 'ApprovedPeers' @()
        Set-ApprovalRecord 'ApprovedPairings' @()
        Set-ApprovalRecord 'ReapprovePeers' @($before)
    }
    return $kept.Count -gt 0
}

function Restore-UnchangedGrant($Previous) {
    $currentHash = if (Test-Path -LiteralPath $GrantFile) { (Get-FileHash -LiteralPath $GrantFile -Algorithm SHA256).Hash } else { $null }
    if (-not $Previous.Hash -or $currentHash -ne $Previous.Hash) { return }
    if ($Previous.Approved) {
        New-ItemProperty -Path $ApprovedKey -Name ApprovedPeers -PropertyType MultiString -Value ([string[]]$Previous.Approved) -Force | Out-Null
    } else {
        Remove-ItemProperty -Path $ApprovedKey -Name ApprovedPeers -ErrorAction SilentlyContinue
    }
    $canRestoreAuthority = $false
    try {
        & $Executable --can-start | Out-Null
        $canRestoreAuthority = $LASTEXITCODE -eq 0
    } catch {}
    if (-not $canRestoreAuthority) {
        Set-Service -Name $ServiceName -StartupType Disabled
        Disable-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
        return
    }
    if ($Previous.Firewall -and -not (Enable-GrantedPeerFirewall)) { return }
    Set-Service -Name $ServiceName -StartupType $Previous.StartType
    if ($Previous.Running) { Start-Service -Name $ServiceName }
}

function Get-ApprovedPeerAddresses([string]$Path, [string[]]$Ids) {
    $settings = Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json
    $addresses = foreach ($id in $Ids) {
        $peers = @($settings.peers | Where-Object { $_.id -ceq $id })
        if ($peers.Count -ne 1 -or -not ($peers[0].host -is [string]) -or -not $peers[0].host.Trim()) {
            throw 'Each approved paired PC needs a current network address'
        }
        $hostAddress = $peers[0].host.Trim()
        $ip = $null
        if ([Net.IPAddress]::TryParse($hostAddress, [ref]$ip)) {
            $resolved = @($ip)
        } elseif ([Uri]::CheckHostName($hostAddress) -eq [UriHostNameType]::Dns) {
            $resolved = @([Net.Dns]::GetHostAddresses($hostAddress))
        } else {
            throw 'An approved PC address cannot be a subnet or firewall keyword'
        }
        if (-not $resolved.Count) { throw 'The approved PC address did not resolve' }
        foreach ($address in $resolved) {
            if ($address.IsIPv4MappedToIPv6) { $address = $address.MapToIPv4() }
            $bytes = $address.GetAddressBytes()
            if ([Net.IPAddress]::IsLoopback($address) -or $address.Equals([Net.IPAddress]::Any) -or
                $address.Equals([Net.IPAddress]::IPv6Any) -or $address.IsIPv6Multicast -or
                ($bytes.Length -eq 4 -and ($bytes[0] -eq 0 -or $bytes[0] -ge 224))) {
                throw 'Approve a paired PC with a unicast network address'
            }
            $address.ToString()
        }
    }
    if (-not $addresses) { throw 'Select at least one paired PC address' }
    @($addresses | Sort-Object -Unique)
}

function Enable-ApprovedPeerFirewall([string[]]$Addresses) {
    # Apply the restriction before starting the service, including upgrades of Private-only rules.
    Set-NetFirewallRule -DisplayName $RuleName -Profile Any -RemoteAddress $Addresses -Enabled True | Out-Null
}

function Enable-GrantedPeerFirewall {
    $scope = & $Executable --firewall-scope
    if ($LASTEXITCODE -ne 0) { throw 'Secure desktop firewall scope is unavailable' }
    $scope = $scope | ConvertFrom-Json
    Set-ApprovalRecord 'ApprovedPairings' @($scope.granted_pairings)
    if (-not $scope.peer_ids.Count) {
        Disable-NetFirewallRule -DisplayName $RuleName
        return $false
    }
    $addresses = @(Get-ApprovedPeerAddresses $scope.source_settings $scope.peer_ids)
    Enable-ApprovedPeerFirewall $addresses
    return $true
}

function Get-StartTypeBeforeUpdate {
    $service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if (-not $service) { return 'Absent' }
    $startType = [string]$service.StartType
    if ($startType -ceq 'Disabled' -and (Test-Path -LiteralPath $GrantFile)) {
        $unfinished = (Get-ItemProperty -LiteralPath $ApprovedKey -Name $UnfinishedValue -ErrorAction SilentlyContinue).$UnfinishedValue
        if ($unfinished -ceq 'Automatic') { return 'Automatic' }
    }
    return $startType
}

function Save-UnfinishedUpdate([string]$StartType) {
    if ($StartType -cne 'Automatic') { Clear-UnfinishedUpdate; return }
    if (-not (Test-Path -LiteralPath $ApprovedKey)) { New-Item -Path $ApprovedKey -Force | Out-Null }
    New-ItemProperty -Path $ApprovedKey -Name $UnfinishedValue -PropertyType String -Value $StartType -Force | Out-Null
}

function Clear-UnfinishedUpdate {
    if (Get-ItemProperty -LiteralPath $ApprovedKey -Name $UnfinishedValue -ErrorAction SilentlyContinue) {
        Remove-ItemProperty -LiteralPath $ApprovedKey -Name $UnfinishedValue
    }
}

function Restore-InstalledGrant {
    # An upgrade keeps an administrator's existing approval. Prepare and Install
    # stop the service and reset its rule; the snapshot survives.
    # Only a service that was Automatic before Prepare starts again. An administrator's untick or a
    # service disabled in Services stays off, even through a silent in-app update.
    $before = $null
    if (Test-Path -LiteralPath $PreparedFile) {
        $before = (Get-Content -LiteralPath $PreparedFile -Raw).Trim()
        Remove-Item -LiteralPath $PreparedFile -Force
    }
    if (-not (Test-Path -LiteralPath $GrantFile)) { return 'none' }
    try {
        if (-not (Clear-OldGrants)) { return 'approve-again' }
        if ($before -cne 'Automatic' -or $KeepOff) { return 'kept-off' }
        & $Executable --can-start | Out-Null
        if ($LASTEXITCODE -ne 0) { return 'stopped' }
        $scope = & $Executable --firewall-scope
        if ($LASTEXITCODE -ne 0) { throw 'Secure desktop firewall scope is unavailable' }
        $scope = $scope | ConvertFrom-Json
        # Readiness shows this list; rewrite it from the snapshot so the two cannot disagree.
        Set-ApprovalRecord 'ApprovedPeers' @($scope.granted_ids)
        Set-ApprovalRecord 'ApprovedPairings' @($scope.granted_pairings)
        if (-not $scope.peer_ids.Count) { return 'stopped' }
        Enable-ApprovedPeerFirewall @(Get-ApprovedPeerAddresses $scope.source_settings $scope.peer_ids)
        Set-Service -Name $ServiceName -StartupType Automatic
        Start-Service -Name $ServiceName
        (Get-Service -Name $ServiceName).WaitForStatus('Running', [TimeSpan]::FromSeconds(15))
        return 'running'
    } catch {
        # Disabled first: a service stuck starting can make Stop-OwnedService throw before it does.
        try { Set-Service -Name $ServiceName -StartupType Disabled } catch {}
        try { Stop-OwnedService } catch {}
        Disable-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
        return 'stopped'
    }
}

if ($Action -eq 'Status') {
    $service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    [pscustomobject]@{Installed = [bool]$service; State = if ($service) { [string]$service.Status } else { 'Absent' };
        GrantsPresent = Test-Path -LiteralPath $GrantFile}
    exit 0
}

if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Administrator approval is required' }
Assert-PlainPath $InstallDir
Assert-PlainPath $StateDir
if (-not $PSCmdlet.ShouldProcess($ServiceName, $Action)) { exit 0 }

# Serialise grant changes in protected storage. A second manager must not revive a revoked pin.
$OperationLock = $null
if ($Action -in @('Prepare', 'Install', 'Approve', 'Revoke', 'Disable')) {
    Assert-ProtectedTree $StateDir -Confidential
    Set-ProtectedDirectory $StateDir
    $lockPath = Join-Path $StateDir 'operation.lock'
    $lockExisted = Test-Path -LiteralPath $lockPath
    $OperationLock = [IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None')
    if (-not $lockExisted) { Set-ProtectedFile $lockPath }
}

try {
switch ($Action) {
    'Prepare' {
        Assert-ProtectedTree $InstallDir
        Assert-ProtectedTree $StateDir -Confidential
        $startType = Get-StartTypeBeforeUpdate
        if ($KeepOff) { $startType = 'Disabled' }
        Save-UnfinishedUpdate $startType
        Stop-OwnedService
        Set-ProtectedDirectory $InstallDir
        Set-ProtectedDirectory $StateDir
        # Install reads this to decide whether an upgrade may start the service again.
        [IO.File]::WriteAllText($PreparedFile, $startType)
        Set-ProtectedFile $PreparedFile
        Write-Output 'Protected secure desktop directories prepared; service stopped'
    }
    'Stop' {
        Stop-OwnedService
        Disable-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
        Write-Output 'Secure desktop stopped for maintenance'
    }
    'Install' {
        if (-not (Test-Path -LiteralPath $Executable -PathType Leaf)) { throw 'The secure worker was not installed' }
        Set-ProtectedInstallOwners $InstallDir
        Assert-ProtectedTree $InstallDir
        Assert-ProtectedTree $StateDir -Confidential
        Stop-OwnedService
        Set-ProtectedDirectory $StateDir
        $service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
        if (-not $service) {
            New-Service -Name $ServiceName -DisplayName 'Beamer Secure Desktop' -StartupType Disabled `
                -BinaryPathName ('"' + $Executable + '" --service') `
                -Description 'Optional input from administrator-approved paired desktops at Windows sign-in and UAC.' | Out-Null
        } else {
            # Not sc.exe config: Windows PowerShell 5.1 passes the quoted path unescaped and sc.exe
            # exits 1639, so every upgrade over an installed service failed.
            $existing = Get-CimInstance -ClassName Win32_Service -Filter "Name='$ServiceName'"
            $change = Invoke-CimMethod -InputObject $existing -MethodName Change -Arguments @{
                PathName = '"' + $Executable + '" --service'; StartName = 'LocalSystem' }
            if ($change.ReturnValue -ne 0) { throw 'Secure desktop service configuration failed' }
        }
        Invoke-Sc @('sdset', $ServiceName, 'D:P(A;;CCLCSWRPWPDTLOCRRC;;;SY)(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;BA)(A;;CCLC;;;AU)')
        Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
        New-NetFirewallRule -DisplayName $RuleName -Direction Inbound -Protocol TCP -LocalPort 24822 `
            -Action Allow -Profile Any -RemoteAddress 127.0.0.1 -Program $Executable -Enabled False | Out-Null
        if (-not (Test-Path -LiteralPath $ApprovedKey)) { New-Item -Path $ApprovedKey -Force | Out-Null }
        New-ItemProperty -Path $ApprovedKey -Name KeyScheme -PropertyType DWord -Value $KeyScheme -Force | Out-Null
        $restored = Restore-InstalledGrant
        Clear-UnfinishedUpdate
        switch ($restored) {
            'approve-again' { Write-Output 'Secure desktop updated and off; approve each computer again' }
            'running' { Write-Output 'Secure desktop updated; approved computers keep their permission' }
            'stopped' { Write-Output 'Secure desktop updated but could not start; approvals are kept' }
            'kept-off' { Write-Output 'Secure desktop updated and left off, as it was before' }
            default { Write-Output 'Secure desktop installed disabled; no peer has gained access' }
        }
    }
    { $_ -in @('Approve', 'Revoke') } {
        if (-not $PeerIds -or $PeerIds.Count -ne 1) { throw 'Select one paired computer' }
        if ($Action -eq 'Approve' -and -not $SettingsPath) { throw 'Select the pairing settings file' }
        if (-not (Get-Service -Name $ServiceName -ErrorAction SilentlyContinue)) { throw 'Install secure desktop first' }
        Assert-ProtectedTree $InstallDir
        Assert-ProtectedTree $StateDir -Confidential
        $previousState = Get-GrantRuntimeState
        Stop-OwnedService
        Disable-NetFirewallRule -DisplayName $RuleName
        try {
            if ($Action -eq 'Approve') {
                Clear-OldGrants | Out-Null
                Enable-ApprovedPeerFirewall @(Get-ApprovedPeerAddresses $SettingsPath $PeerIds)
                $result = & $Executable --approve --settings $SettingsPath --peer-id @PeerIds
            } else {
                $result = & $Executable --revoke --peer-id @PeerIds
            }
            if ($LASTEXITCODE -ne 0) { throw 'Secure desktop permission change refused' }
            Disable-NetFirewallRule -DisplayName $RuleName
            $approved = $result | ConvertFrom-Json
            $approved = @($approved)
            $startAllowed = $true
            if ($Action -eq 'Revoke') {
                & $Executable --can-start | Out-Null
                $startAllowed = $LASTEXITCODE -eq 0
            }
            Set-ApprovalRecord 'ApprovedPeers' $approved
            Remove-ReapprovalRecord $PeerIds
            if ($approved.Count) {
                if ($startAllowed -and (Enable-GrantedPeerFirewall)) {
                    Set-Service -Name $ServiceName -StartupType Automatic
                    Start-Service -Name $ServiceName
                    (Get-Service -Name $ServiceName).WaitForStatus('Running', [TimeSpan]::FromSeconds(15))
                } else {
                    Disable-NetFirewallRule -DisplayName $RuleName
                }
            } else {
                Set-ApprovalRecord 'ApprovedPairings' @()
                Disable-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
            }
        } catch {
            Stop-OwnedService
            Disable-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
            Restore-UnchangedGrant $previousState
            throw
        }
        Clear-UnfinishedUpdate
        Write-Output 'Secure input permission changed for the selected computer'
    }
    'Disable' {
        Stop-OwnedService
        Disable-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $GrantFile) { Remove-Item -LiteralPath $GrantFile -Force }
        Clear-UnfinishedUpdate
        foreach ($name in 'ApprovedPeers', 'ApprovedPairings', 'ReapprovePeers') { Set-ApprovalRecord $name @() }
        Write-Output 'Secure desktop stopped and all grants removed'
    }
    'Remove' {
        Stop-OwnedService
        if (Get-Service -Name $ServiceName -ErrorAction SilentlyContinue) { Invoke-Sc @('delete', $ServiceName) }
        Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
        if (Test-Path -LiteralPath $ApprovedKey) { Remove-Item -LiteralPath $ApprovedKey -Recurse -Force }
        if (Test-Path -LiteralPath $StateDir) {
            Assert-ProtectedTree $StateDir -Confidential
            foreach ($item in Get-ChildItem -Force -LiteralPath $StateDir -Recurse) { Assert-PlainPath $item.FullName }
            Remove-Item -LiteralPath $StateDir -Recurse -Force
        }
        if (Test-Path -LiteralPath $InstallDir) {
            Assert-ProtectedTree $InstallDir
            foreach ($item in Get-ChildItem -Force -LiteralPath $InstallDir -Recurse) { Assert-PlainPath $item.FullName }
            Remove-InstalledFiles $InstallDir
        }
        Write-Output 'Secure desktop service, firewall rule, grants and files removed'
    }
}
} finally {
    if ($OperationLock) { $OperationLock.Dispose() }
}
