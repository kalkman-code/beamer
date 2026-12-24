[CmdletBinding()]
param(
    [string]$ExePath,
    [string]$UserSid,
    [switch]$Remove,
    [switch]$CheckShared,
    [switch]$CheckLeft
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
if ($PSVersionTable.PSEdition -ne 'Core') {
    $env:PSModulePath = "$PSHOME\Modules"
    $env:PATH = [Environment]::SystemDirectory + ';' + [Environment]::GetFolderPath('Windows')
}

function Resolve-BeamerUserSid([string]$Identity) {
    if ($Identity -match '^S-1-') {
        return ([Security.Principal.SecurityIdentifier]$Identity).Value
    }
    return ([Security.Principal.NTAccount]$Identity).Translate([Security.Principal.SecurityIdentifier]).Value
}

function Get-BeamerAdministratorPreference([string]$UserSid) {
    $key = [Microsoft.Win32.Registry]::Users.OpenSubKey("$UserSid\Software\KalkmanCode\Beamer")
    if ($null -eq $key) { return $null }
    try {
        if ($key.GetValueKind('RunAsAdministrator') -ne [Microsoft.Win32.RegistryValueKind]::DWord) { return $false }
        return $key.GetValue('RunAsAdministrator', 0) -eq 1
    } catch [System.IO.IOException] {
        return $null
    } finally {
        $key.Dispose()
    }
}

function Update-BeamerAutostart([string]$ExePath, [string]$UserSid, [switch]$Remove) {
    $expectedPath = [IO.Path]::GetFullPath($ExePath)
    $preference = if (-not $Remove) { Get-BeamerAdministratorPreference -UserSid $UserSid }
    $runLevel = if ($preference) { 'HighestAvailable' } else { 'LeastPrivilege' }
    # -TaskPath throws when that folder holds no task, so a PC with an empty root folder failed
    # maintenance with exit code 1 (GitHub #46). Every Windows has tasks somewhere.
    foreach ($task in @(Get-ScheduledTask -ErrorAction Stop | Where-Object { $_.TaskPath -eq '\' })) {
        if ($task.TaskName -ne 'Beamer' -and $task.TaskName -notlike 'Beamer-*') { continue }
        [xml]$xml = Export-ScheduledTask -TaskName $task.TaskName -TaskPath '\' -ErrorAction Stop
        $ns = New-Object Xml.XmlNamespaceManager($xml.NameTable)
        $ns.AddNamespace('t', 'http://schemas.microsoft.com/windows/2004/02/mit/task')
        $principals = $xml.SelectNodes('/t:Task/t:Principals/t:Principal', $ns)
        $actions = $xml.SelectNodes('/t:Task/t:Actions/*', $ns)
        if ($principals.Count -ne 1 -or $actions.Count -ne 1 -or $actions[0].LocalName -ne 'Exec') { continue }
        $principal = $principals[0]
        if ($principal.LogonType -ne 'InteractiveToken') { continue }
        try {
            if ((Resolve-BeamerUserSid $principal.UserId) -ne $UserSid) { continue }
            $command = [string]$actions[0].Command
            if (-not [IO.Path]::IsPathRooted($command)) { continue }
            if (-not [string]::Equals([IO.Path]::GetFullPath($command), $expectedPath, [StringComparison]::OrdinalIgnoreCase)) { continue }
        } catch { continue }
        if ($Remove) {
            Unregister-ScheduledTask -InputObject $task -Confirm:$false -ErrorAction Stop
            continue
        }
        # Older per-account tasks can carry the only record of an administrator's choice.
        if ($null -eq $preference -and $task.TaskName -ne 'Beamer') { continue }
        $runLevelNode = $principal.SelectSingleNode('t:RunLevel', $ns)
        $currentRunLevel = if ($null -eq $runLevelNode) { 'LeastPrivilege' } else { $runLevelNode.InnerText }
        if ($currentRunLevel -eq $runLevel) { continue }
        # Keep the existing task definition: disabled startup, arguments and logon triggers are user choices.
        if ($null -eq $runLevelNode) {
            $runLevelNode = $xml.CreateElement('RunLevel', $principal.NamespaceURI)
            [void]$principal.AppendChild($runLevelNode)
        }
        $runLevelNode.InnerText = $runLevel
        Register-ScheduledTask -TaskName $task.TaskName -TaskPath '\' -Xml $xml.OuterXml -Force -ErrorAction Stop | Out-Null
    }
}

# Windows' Mobile Hotspot and Internet Connection Sharing give the sharing PC 192.168.137.1 on an
# "Unidentified network" that is always Public and has no entry in Settings to make Private, so the
# Private rules never reached it and a hotspot client could not drive its host (GitHub #73). These
# rules open the same ports on Public only for traffic addressed to that one sharing address from
# its own /24. A cafe or office network does not normally give a client that address; a hostile
# DHCP server could, and then its 192.168.137.x devices reach the authenticated receiver and the
# pairing port, as any machine on a Private network can.
$script:HotspotLocalAddress = '192.168.137.1'
$script:HotspotRemoteAddress = '192.168.137.0/24'
$script:BeamerFirewallRuleNames = @(
    'Beamer Receiver (TCP-In)', 'Beamer Pairing (UDP-In)', 'Beamer Pairing (TCP-In)',
    'Beamer Receiver Hotspot (TCP-In)', 'Beamer Pairing Hotspot (UDP-In)', 'Beamer Pairing Hotspot (TCP-In)'
)

function Remove-BeamerFirewall([string]$ExePath) {
    foreach ($name in $script:BeamerFirewallRuleNames) {
        foreach ($rule in @(Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue)) {
            $filter = $rule | Get-NetFirewallApplicationFilter -ErrorAction Stop
            if ([string]::Equals($filter.Program, $ExePath, [StringComparison]::OrdinalIgnoreCase)) {
                $rule | Remove-NetFirewallRule -ErrorAction Stop
            }
        }
    }
}

function Repair-BeamerFirewall([string]$ExePath) {
    Remove-BeamerFirewall -ExePath $ExePath
    $rules = @(
        @{ Name = 'Beamer Receiver (TCP-In)'; Protocol = 'TCP'; Port = 24820 },
        @{ Name = 'Beamer Pairing (UDP-In)'; Protocol = 'UDP'; Port = 24821 },
        @{ Name = 'Beamer Pairing (TCP-In)'; Protocol = 'TCP'; Port = 24821 }
    )
    foreach ($rule in $rules) {
        New-NetFirewallRule -DisplayName $rule.Name -Direction Inbound -Protocol $rule.Protocol -LocalPort $rule.Port -Action Allow -Profile Private -Program $ExePath -ErrorAction Stop | Out-Null
    }
    $hotspotRules = @(
        @{ Name = 'Beamer Receiver Hotspot (TCP-In)'; Protocol = 'TCP'; Port = 24820 },
        @{ Name = 'Beamer Pairing Hotspot (UDP-In)'; Protocol = 'UDP'; Port = 24821 },
        @{ Name = 'Beamer Pairing Hotspot (TCP-In)'; Protocol = 'TCP'; Port = 24821 }
    )
    foreach ($rule in $hotspotRules) {
        New-NetFirewallRule -DisplayName $rule.Name -Direction Inbound -Protocol $rule.Protocol -LocalPort $rule.Port -Action Allow -Profile Public -LocalAddress $script:HotspotLocalAddress -RemoteAddress $script:HotspotRemoteAddress -Program $ExePath -ErrorAction Stop | Out-Null
    }
}

function Repair-BeamerGameInput {
    if (Get-Service -Name 'GameInputSvc' -ErrorAction SilentlyContinue) {
        try {
            Restart-Service -Name 'GameInputSvc' -ErrorAction Stop
        } catch {
            # The receiver can still run; its remote controller reports when a local click is needed.
            Write-Warning 'GameInput could not be restarted. A local click may be needed to release remote controller focus.'
        }
    }
}

function Update-BeamerGameInputRecovery([switch]$Remove) {
    $taskName = 'Beamer-GameInputRecovery'
    if ($Remove) {
        if (Get-ScheduledTask -TaskName $taskName -TaskPath '\' -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskName $taskName -TaskPath '\' -Confirm:$false -ErrorAction Stop
        }
        return
    }

    $scheduler = New-Object -ComObject 'Schedule.Service'
    $scheduler.Connect()
    $folder = $scheduler.GetFolder('\')
    $definition = $scheduler.NewTask(0)
    $definition.RegistrationInfo.Description = 'Restarts GameInput when its service window blocks remote pointer control.'
    $definition.Principal.UserId = 'S-1-5-18'
    $definition.Principal.LogonType = 5
    $definition.Principal.RunLevel = 1
    $definition.Settings.Enabled = $true
    $definition.Settings.AllowDemandStart = $true
    $definition.Settings.DisallowStartIfOnBatteries = $false
    $definition.Settings.StopIfGoingOnBatteries = $false
    $definition.Settings.ExecutionTimeLimit = 'PT30S'
    $definition.Settings.MultipleInstances = 2
    $windows = [Environment]::GetFolderPath([Environment+SpecialFolder]::Windows)
    $action = $definition.Actions.Create(0)
    $action.Path = Join-Path $windows 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $action.Arguments = '-NoLogo -NoProfile -NonInteractive -Command "Restart-Service -Name ''GameInputSvc'' -ErrorAction Stop"'
    $action.WorkingDirectory = Join-Path $windows 'System32'
    # Set the protected ACL at registration: no interval with an elevated, user-writable task.
    # Owner is Administrators, not SYSTEM: a UAC-elevated token cannot assign SYSTEM as owner
    # (0xD000005A, STATUS_INVALID_OWNER). An SSH admin token can, so SSH tests never caught it.
    $sddl = 'O:BAG:SYD:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;GRGX;;;IU)'
    $folder.RegisterTaskDefinition($taskName, $definition, (0x6 -bor 0x10), 'S-1-5-18', $null, 5, $sddl) | Out-Null
}

$script:BeamerUninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{9A4E2B1F-4309-4E65-B86D-C7B9F4F64D01}_is1'

function Assert-BeamerPlainPath([string]$Path) {
    if (-not $Path) { throw 'Installer maintenance requires a plain path.' }
    $cursor = [IO.Path]::GetFullPath($Path)
    while ($cursor) {
        try {
            $item = Get-Item -Force -LiteralPath $cursor -ErrorAction Stop
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw 'Installer maintenance refuses redirected paths.'
            }
        } catch [System.Management.Automation.ItemNotFoundException] {
        }
        $parent = [IO.Path]::GetDirectoryName($cursor)
        if (-not $parent -or $parent -eq $cursor) { break }
        $cursor = $parent
    }
}

function Get-BeamerMaintenanceBase {
    return Join-Path ([Environment]::GetFolderPath([Environment+SpecialFolder]::ProgramFiles)) 'Beamer\Maintenance'
}

function Get-BeamerSecureDirectory {
    return Join-Path ([Environment]::GetFolderPath([Environment+SpecialFolder]::ProgramFiles)) 'Beamer Secure Desktop'
}

function Get-BeamerSecureStateDirectory {
    return Join-Path ([Environment]::GetFolderPath([Environment+SpecialFolder]::CommonApplicationData)) 'BeamerSecureDesktop'
}

function Get-BeamerPathOwner([string]$Path) {
    return (Get-Acl -LiteralPath $Path).GetOwner([Security.Principal.SecurityIdentifier]).Value
}

function Get-BeamerProfileImagePath([string]$UserSid) {
    $key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey("SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\$UserSid")
    if ($null -eq $key) { return $null }
    try { return [string]$key.GetValue('ProfileImagePath') } finally { $key.Dispose() }
}

function Get-BeamerUserRegistrations([string]$UserSid) {
    $results = @()
    foreach ($view in @('Registry64', 'Registry32')) {
        $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey('Users', $view)
        try {
            $key = $base.OpenSubKey("$UserSid\$($script:BeamerUninstallKey)")
            if ($null -eq $key) { continue }
            try {
                foreach ($name in @('Inno Setup: App Path', 'InstallLocation')) {
                    $value = $key.GetValue($name)
                    if ($value) { $results += [string]$value }
                }
            } finally { $key.Dispose() }
        } finally { $base.Dispose() }
    }
    return @($results)
}

function Test-BeamerInsideDirectory([string]$Path, [string]$Parent) {
    if (-not $Path -or -not $Parent) { return $false }
    try {
        $a = [IO.Path]::GetFullPath($Path).TrimEnd('\', '/')
        $b = [IO.Path]::GetFullPath($Parent).TrimEnd('\', '/')
    } catch { return $false }
    return $a.StartsWith($b + '\', [StringComparison]::OrdinalIgnoreCase)
}

function Assert-BeamerTargetExe([string]$ExePath, [string]$UserSid, [string]$SelfSid, [string]$ScriptRoot, [switch]$ExeMissing) {
    if ($ExePath -notmatch '^[A-Za-z]:\\' -or $ExePath.Contains('"') -or $ExePath.Contains('%') -or
        $ExePath -match '(?:^|[\\/])\.\.(?:[\\/]|$)' -or [IO.Path]::GetFileName($ExePath) -ine 'Beamer.exe') {
        throw 'Installer maintenance requires the installed Beamer.exe path.'
    }
    if ($ScriptRoot) {
        $maintenanceBase = Get-BeamerMaintenanceBase
        if (Test-BeamerInsideDirectory $ScriptRoot $maintenanceBase) {
            $folderSid = Split-Path -Leaf ($ScriptRoot.TrimEnd('\', '/'))
            if (-not [string]::Equals($folderSid, $UserSid, [StringComparison]::OrdinalIgnoreCase)) {
                throw 'Installer maintenance copy does not match the target user.'
            }
        }
    }
    Assert-BeamerPlainPath $ExePath
    if (-not $ExeMissing) {
        $owner = Get-BeamerPathOwner $ExePath
        $allowedOwners = if ($UserSid -eq $SelfSid) { @($UserSid, 'S-1-5-32-544') } else { @($UserSid) }
        if ($owner -notin $allowedOwners) {
            throw 'Installer maintenance refuses an executable owned by another account.'
        }
    }
    $directory = [IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($ExePath))
    $profile = Get-BeamerProfileImagePath $UserSid
    $inProfile = $profile -and (Test-BeamerInsideDirectory $directory $profile)
    $registered = $false
    foreach ($candidate in @(Get-BeamerUserRegistrations $UserSid)) {
        if (Test-BeamerSamePath $candidate $directory) { $registered = $true; break }
    }
    if (-not $inProfile -and -not $registered) {
        throw 'Installer maintenance refuses an executable outside the user''s installation.'
    }
}

function Get-BeamerMachineRegistration([string]$View) {
    $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine', $View)
    try {
        $key = $base.OpenSubKey($script:BeamerUninstallKey)
        if ($null -eq $key) { return $null }
        try {
            $directory = $key.GetValue('Inno Setup: App Path')
            if (-not $directory) { $directory = $key.GetValue('InstallLocation') }
            return $directory
        } finally { $key.Dispose() }
    } finally { $base.Dispose() }
}

function Remove-BeamerMachineRegistration([string]$View) {
    $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine', $View)
    try { $base.DeleteSubKeyTree($script:BeamerUninstallKey, $false) } finally { $base.Dispose() }
}

function Get-BeamerShortcutTarget([string]$Path) {
    $shell = New-Object -ComObject 'WScript.Shell'
    return $shell.CreateShortcut($Path).TargetPath
}

function Get-BeamerCommonShortcutPath {
    $folder = [Environment]::GetFolderPath([Environment+SpecialFolder]::CommonPrograms)
    if (-not $folder) { return $null }
    return Join-Path $folder 'Beamer.lnk'
}

function Test-BeamerSamePath([string]$Left, [string]$Right) {
    if (-not $Left -or -not $Right) { return $false }
    try {
        $a = [IO.Path]::GetFullPath($Left).TrimEnd('\', '/')
        $b = [IO.Path]::GetFullPath($Right).TrimEnd('\', '/')
    } catch { return $false }
    return [string]::Equals($a, $b, [StringComparison]::OrdinalIgnoreCase)
}

function Remove-BeamerLegacyMachineEntries([string]$ExePath) {
    $directory = $ExePath.Substring(0, [Math]::Max(0, $ExePath.LastIndexOfAny([char[]]'\/')))
    foreach ($view in @('Registry64', 'Registry32')) {
        if (Test-BeamerSamePath (Get-BeamerMachineRegistration $view) $directory) {
            Remove-BeamerMachineRegistration $view
        }
    }
    $shortcut = Get-BeamerCommonShortcutPath
    if ($shortcut -and (Test-Path -LiteralPath $shortcut -PathType Leaf)) {
        Assert-BeamerPlainPath $shortcut
        if (Test-BeamerSamePath (Get-BeamerShortcutTarget $shortcut) $ExePath) {
            Remove-Item -LiteralPath $shortcut -Force
        }
    }
}

function Test-BeamerUsedByAnotherAccount([string]$ExePath, [string]$UserSid) {
    $base = Get-BeamerMaintenanceBase
    if (Test-Path -LiteralPath $base) {
        Assert-BeamerPlainPath $base
        foreach ($folder in @(Get-ChildItem -Force -LiteralPath $base)) {
            if ($folder.Name -notmatch '^S-1-[0-9]+(-[0-9]+)+$' -or $folder.Name -eq $UserSid) { continue }
            if ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
            if (-not (Test-Path -LiteralPath (Join-Path $folder.FullName 'Install-Maintenance.ps1') -PathType Leaf)) { continue }
            if (Get-BeamerProfileImagePath $folder.Name) { return $true }
        }
    }
    $directory = [IO.Path]::GetDirectoryName($ExePath)
    foreach ($view in @('Registry64', 'Registry32')) {
        $registered = Get-BeamerMachineRegistration $view
        if ($registered -and -not (Test-BeamerSamePath $registered $directory)) { return $true }
    }
    return $false
}

function Get-BeamerSecureApprovalSource {
    $worker = Join-Path (Get-BeamerSecureDirectory) 'BeamerSecure.exe'
    Assert-BeamerPlainPath $worker
    if (-not (Test-Path -LiteralPath $worker -PathType Leaf)) { return $null }
    $grants = Join-Path (Get-BeamerSecureStateDirectory) 'grants.dat'
    Assert-BeamerPlainPath $grants
    if (-not (Test-Path -LiteralPath $grants -PathType Leaf)) { return $null }
    foreach ($mode in @('--grant-source', '--firewall-scope')) {
        $answer = & $worker $mode
        if ($LASTEXITCODE -ne 0) { continue }
        $source = ($answer | ConvertFrom-Json).source_settings
        if ($source) { return $source }
    }
    throw 'Beamer could not tell whose secure desktop approvals are stored, so they were not checked.'
}

function Disable-BeamerSecureDesktop {
    $manager = Join-Path (Get-BeamerSecureDirectory) 'Manage-SecureDesktop.ps1'
    Assert-BeamerPlainPath $manager
    $powershell = Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\powershell.exe'
    & $powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $manager -Action Disable | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Secure desktop approvals could not be removed.' }
}

function Remove-BeamerSecureDesktop([string]$ExePath, [string]$UserSid) {
    if (Test-BeamerUsedByAnotherAccount -ExePath $ExePath -UserSid $UserSid) { return }
    $manager = Join-Path (Get-BeamerSecureDirectory) 'Manage-SecureDesktop.ps1'
    Assert-BeamerPlainPath $manager
    if (-not (Test-Path -LiteralPath $manager -PathType Leaf)) {
        if (Get-Service -Name 'BeamerSecureDesktop' -ErrorAction SilentlyContinue) { throw 'Secure desktop could not be removed.' }
        return
    }
    $powershell = Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\powershell.exe'
    & $powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $manager -Action Remove | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Secure desktop could not be removed.' }
}

function Test-BeamerAdministratorPartsLeft([string]$ExePath, [string]$UserSid) {
    foreach ($task in @(Get-ScheduledTask -ErrorAction Stop | Where-Object { $_.TaskPath -eq '\' })) {
        if ($task.TaskName -eq 'Beamer-GameInputRecovery') {
            if (-not (Test-BeamerUsedByAnotherAccount -ExePath $ExePath -UserSid $UserSid)) { return $true }
        } elseif ($task.TaskName -eq 'Beamer' -or $task.TaskName -like 'Beamer-*') {
            foreach ($action in @($task.Actions)) {
                if (Test-BeamerSamePath ([string]$action.Execute).Trim('"') $ExePath) { return $true }
            }
        }
    }
    foreach ($rule in @(Get-NetFirewallRule -ErrorAction Stop | Where-Object { $_.DisplayName -in $script:BeamerFirewallRuleNames })) {
        $filter = $rule | Get-NetFirewallApplicationFilter -ErrorAction Stop
        if ([string]::Equals($filter.Program, $ExePath, [StringComparison]::OrdinalIgnoreCase)) { return $true }
    }
    return $false
}

function Remove-BeamerDepartingApprovals([string]$UserSid) {
    $source = Get-BeamerSecureApprovalSource
    if ($source -and (Test-BeamerInsideDirectory $source (Get-BeamerProfileImagePath $UserSid))) {
        Disable-BeamerSecureDesktop
    }
}

function Remove-BeamerSharedComponents([string]$ExePath, [string]$UserSid) {
    if (Test-BeamerUsedByAnotherAccount -ExePath $ExePath -UserSid $UserSid) {
        Remove-BeamerDepartingApprovals -UserSid $UserSid
    } else {
        Update-BeamerGameInputRecovery -Remove
    }
}

$script:BeamerSignerThumbprint = 'EA6F2A81A84E49D31FF7965A50D7DE771601DA0A'
$script:BeamerCleanupCodes = @{ Cleared = 0; Left = 20; Refused = 21 }

function New-BeamerProtectedFolder {
    $parent = Split-Path -Parent (Get-BeamerMaintenanceBase)
    Assert-BeamerPlainPath $parent
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetSecurityDescriptorSddlForm('O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)')
    $path = Join-Path $parent ('Cleanup-' + [guid]::NewGuid().ToString('N'))
    [IO.Directory]::CreateDirectory($path, $acl) | Out-Null
    return $path
}

function Copy-BeamerExecutable([string]$Source, [string]$Target) {
    $from = [IO.File]::Open($Source, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
    try {
        if ($from.Length -gt 200MB) { throw 'Beamer.exe is larger than any Beamer release.' }
        $to = [IO.File]::Open($Target, [IO.FileMode]::CreateNew)
        try { $from.CopyTo($to) } finally { $to.Dispose() }
    } finally { $from.Dispose() }
}

function Invoke-BeamerCleanupCopy([string]$Copy, [string]$UserSid) {
    $folder = Split-Path -Parent $Copy
    $system = [Environment]::SystemDirectory
    $windows = Split-Path -Parent $system
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.FileName = $Copy
    $start.Arguments = "--clear-unpacked-copies --user-sid $UserSid"
    $start.WorkingDirectory = $folder
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.EnvironmentVariables.Clear()
    $start.EnvironmentVariables['SystemRoot'] = $windows
    $start.EnvironmentVariables['windir'] = $windows
    $start.EnvironmentVariables['SystemDrive'] = $windows.Substring(0, 2)
    $start.EnvironmentVariables['PATH'] = "$system;$windows"
    foreach ($name in @('LOCALAPPDATA', 'TEMP', 'TMP', 'APPDATA', 'USERPROFILE')) {
        $start.EnvironmentVariables[$name] = $folder
    }
    $process = [Diagnostics.Process]::Start($start)
    try {
        if (-not $process.WaitForExit(600000)) {
            & (Join-Path $system 'taskkill.exe') /PID $process.Id /T /F 2>&1 | Out-Null
            throw 'The clean-up of unpacked copies did not finish.'
        }
        return $process.ExitCode
    } finally { $process.Dispose() }
}

function Remove-BeamerProtectedFolder([string]$Path) {
    for ($attempt = 0; $attempt -lt 20 -and (Test-Path -LiteralPath $Path); $attempt++) {
        if ($attempt) { Start-Sleep -Milliseconds 250 }
        Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $Path) { Write-Warning "Could not remove $Path" }
}

function Clear-BeamerUnpackedCopies([string]$ExePath, [string]$UserSid, [string]$ScriptRoot) {
    $folder = $null
    try {
        if (-not (Test-BeamerSamePath $ScriptRoot (Join-Path (Get-BeamerMaintenanceBase) $UserSid))) {
            return $script:BeamerCleanupCodes.Cleared
        }
        $copies = Join-Path (Get-BeamerProfileImagePath $UserSid) 'AppData\Local\Beamer\Runtime'
        if (-not (Test-Path -LiteralPath $copies) -or -not @(Get-ChildItem -Force -LiteralPath $copies).Count) {
            return $script:BeamerCleanupCodes.Cleared
        }
        $shipped = [IO.File]::ReadAllText((Join-Path $ScriptRoot 'Beamer.sha256')).Trim()
        if ($shipped -notmatch '^[a-fA-F0-9]{64}$') { throw 'Setup left no record of the installed Beamer.exe.' }
        $folder = New-BeamerProtectedFolder
        $copy = Join-Path $folder 'Beamer.exe'
        Copy-BeamerExecutable $ExePath $copy
        if ((Get-FileHash -LiteralPath $copy -Algorithm SHA256).Hash -ine $shipped) {
            throw 'Beamer.exe is not the file Setup installed.'
        }
        $signature = Get-AuthenticodeSignature -LiteralPath $copy
        if ($signature.Status -ne 'Valid' -or $null -eq $signature.SignerCertificate -or
            $signature.SignerCertificate.Thumbprint -ine $script:BeamerSignerThumbprint) {
            throw 'Beamer.exe is not signed by Kalkman Code.'
        }
        switch (Invoke-BeamerCleanupCopy $copy $UserSid) {
            0 { return $script:BeamerCleanupCodes.Cleared }
            1 { return $script:BeamerCleanupCodes.Left }
            default { return $script:BeamerCleanupCodes.Refused }
        }
    } catch {
        Write-Warning "Unpacked copies were kept: $_"
        return $script:BeamerCleanupCodes.Refused
    } finally {
        if ($folder) { Remove-BeamerProtectedFolder $folder }
    }
}

function Remove-BeamerProtectedMaintenanceCopy([string]$ScriptRoot, [string]$UserSid) {
    $base = Get-BeamerMaintenanceBase
    $expected = Join-Path $base $UserSid
    if (-not [string]::Equals($ScriptRoot.TrimEnd('\'), $expected, [StringComparison]::OrdinalIgnoreCase)) { return }
    foreach ($path in @($expected, $base, (Split-Path -Parent $base))) {
        if ((Get-Item -Force -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint) { return }
    }
    foreach ($item in @(Get-ChildItem -Force -LiteralPath $expected -Recurse)) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { return }
    }
    Remove-Item -LiteralPath $expected -Recurse -Force
    foreach ($path in @($base, (Split-Path -Parent $base))) {
        if (@(Get-ChildItem -Force -LiteralPath $path).Count -eq 0) { Remove-Item -LiteralPath $path -Force }
    }
}

if ($MyInvocation.InvocationName -ne '.') {
    if ($CheckShared -or $CheckLeft) {
        try {
            $UserSid = ([Security.Principal.SecurityIdentifier]$UserSid).Value
            $answer = if ($CheckLeft) {
                if (Test-BeamerAdministratorPartsLeft -ExePath $ExePath -UserSid $UserSid) { 'left' } else { 'none' }
            } elseif (Test-BeamerUsedByAnotherAccount -ExePath $ExePath -UserSid $UserSid) { 'shared' } else { 'alone' }
            [Console]::Out.WriteLine($answer)
            exit 0
        } catch {
            [Console]::Out.WriteLine($_.Exception.Message)
            exit 1
        }
    }
    try {
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = New-Object Security.Principal.WindowsPrincipal($identity)
        if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
            throw 'Installer maintenance requires administrator permission.'
        }
        $exeMissing = -not (Test-Path -LiteralPath $ExePath -PathType Leaf)
        if (-not [IO.Path]::IsPathRooted($ExePath) -or [IO.Path]::GetFileName($ExePath) -ine 'Beamer.exe' -or ($exeMissing -and -not $Remove)) {
            throw 'Installer maintenance requires the installed Beamer.exe path.'
        }
        $ExePath = [IO.Path]::GetFullPath($ExePath)
        $UserSid = ([Security.Principal.SecurityIdentifier]$UserSid).Value
        Assert-BeamerTargetExe -ExePath $ExePath -UserSid $UserSid -SelfSid $identity.User.Value -ScriptRoot $PSScriptRoot -ExeMissing:$exeMissing
        if ($Remove.IsPresent) { Remove-BeamerSecureDesktop -ExePath $ExePath -UserSid $UserSid }
        Update-BeamerAutostart -ExePath $ExePath -UserSid $UserSid -Remove:$Remove
        Remove-BeamerLegacyMachineEntries -ExePath $ExePath
        if ($Remove) {
            Remove-BeamerFirewall -ExePath $ExePath
            Remove-BeamerSharedComponents -ExePath $ExePath -UserSid $UserSid
            $cleanup = Clear-BeamerUnpackedCopies -ExePath $ExePath -UserSid $UserSid -ScriptRoot $PSScriptRoot
            Remove-BeamerProtectedMaintenanceCopy -ScriptRoot $PSScriptRoot -UserSid $UserSid
            exit $cleanup
        } else {
            Repair-BeamerFirewall -ExePath $ExePath
            Update-BeamerGameInputRecovery
            Repair-BeamerGameInput
        }
        exit 0
    } catch {
        $failure = $_
        $self = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        $sameAccount = $false
        try { $sameAccount = ([Security.Principal.SecurityIdentifier]$UserSid).Value -eq $self } catch { $sameAccount = $false }
        if ($sameAccount) {
            try {
                $failure | Format-List * -Force | Out-String |
                    Set-Content -LiteralPath (Join-Path $PSScriptRoot 'install-maintenance.log') -Encoding UTF8
            } catch {
                Write-Warning "Could not write the maintenance log: $_"
            }
        }
        Write-Error $failure -ErrorAction Continue
        exit 1
    }
}
