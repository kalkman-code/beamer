$ErrorActionPreference = 'Stop'
$source = Join-Path $PSScriptRoot '../win_app/Manage-SecureDesktop.ps1'
$tokens = $null
$errors = $null
$tree = [Management.Automation.Language.Parser]::ParseFile($source, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'Manager syntax is invalid' }
# Import only the two pure orchestration helpers. Never execute the manager entry point.
$names = @('Get-GrantRuntimeState', 'Restore-UnchangedGrant', 'Restore-InstalledGrant', 'Set-ApprovalRecord', 'Remove-ReapprovalRecord', 'Clear-OldGrants', 'Get-StartTypeBeforeUpdate')
foreach ($name in $names) {
    $definition = $tree.Find({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name }, $true)
    if (-not $definition) { throw "Missing helper $name" }
    . ([scriptblock]::Create($definition.Extent.Text))
}
$ServiceName = 'SyntheticSecureService'
$UnfinishedValue = 'UnfinishedStartType'
function Clear-UnfinishedUpdate { }
function Save-UnfinishedUpdate { param($StartType) $script:saved = $StartType }
$RuleName = 'SyntheticSecureRule'
$GrantFile = 'SyntheticGrant'
$ApprovedKey = 'SyntheticRegistry'
$script:actions = [Collections.Generic.List[string]]::new()
$script:hash = 'unchanged-ciphertext-hash'
$script:exists = $true
function Test-Path { param($LiteralPath) return $script:exists }
function Get-FileHash { param($LiteralPath, $Algorithm) return @{ Hash=$script:hash } }
function Get-Service { param($Name) return @{StartType='Automatic'; Status='Running'} }
function Get-NetFirewallRule { param($DisplayName, $ErrorAction) return @{ Enabled='True' } }
function Get-ItemProperty { param($LiteralPath, $Name, $ErrorAction) return @{ ApprovedPeers=@('SyntheticPeer'); ReapprovePeers=@('SyntheticPeer') } }
function New-ItemProperty { param($Path, $Name, $PropertyType, $Value, [switch]$Force) $script:actions.Add('metadata:' + ($Value -join ',')) }
function Remove-ItemProperty { param($Path, $Name, $ErrorAction) $script:actions.Add($(if ($Name -eq 'ApprovedPeers') { 'clear-metadata' } else { 'clear-' + $Name })) }
function Set-Service { param($Name, $StartupType) $script:actions.Add('startup:' + $StartupType) }
function Enable-NetFirewallRule { param($DisplayName) $script:actions.Add('firewall') }
function Disable-NetFirewallRule { param($DisplayName, $ErrorAction) $script:actions.Add('firewall-off') }
function Start-Service { param($Name) $script:actions.Add('start') }
# The real helper asks the worker for the effective scope; its own cases are in test_secure_firewall.py.
function Enable-GrantedPeerFirewall { $script:actions.Add('firewall'); return $true }
$script:activationCode = 0
$Executable = {
    param($Mode)
    if ($Mode -ne '--can-start') { throw 'Unexpected recovery executable mode' }
    if ($script:activationCode -eq -1) { throw 'Synthetic capability query failure' }
    $global:LASTEXITCODE = $script:activationCode
}

$before = Get-GrantRuntimeState
Restore-UnchangedGrant $before
if (($script:actions -join ';') -cne 'metadata:SyntheticPeer;firewall;startup:Automatic;start') {
    throw 'Failed operation did not restore the exact unchanged runtime state'
}
foreach ($case in @('changed', 'missing', 'unknown-previous')) {
    $script:actions.Clear()
    $script:hash = if ($case -eq 'changed') { 'changed-ciphertext-hash' } else { $before.Hash }
    $script:exists = $case -ne 'missing'
    $prior = $before.Clone()
    if ($case -eq 'unknown-previous') { $prior.Hash = $null }
    Restore-UnchangedGrant $prior
    if ($script:actions.Count) { throw 'Changed or unknown grants restored authority' }
}
$script:exists = $true
$script:hash = $before.Hash
$script:actions.Clear()
$before.Running = $false
$before.Firewall = $false
$before.StartType = 'Disabled'
$before.Approved = $null
Restore-UnchangedGrant $before
if (($script:actions -join ';') -cne 'clear-metadata;startup:Disabled') {
    throw 'Previously disabled runtime gained authority'
}
Write-Output 'PASS five manager recovery cases; all services, registry and firewall calls were synthetic'

$before.Running = $true
$before.Firewall = $true
$before.StartType = 'Automatic'
$before.Approved = @('SyntheticPeer')
foreach ($code in @(1, 2, -1)) {
    $script:activationCode = $code
    $script:actions.Clear()
    Restore-UnchangedGrant $before
    if (($script:actions -join ';') -cne 'metadata:SyntheticPeer;startup:Disabled;firewall-off') {
        throw 'Disabled or unavailable recovery capability restored runtime authority'
    }
}
$script:activationCode = 0
Write-Output 'PASS three disabled recovery cases; grant metadata preserved, runtime authority stays disabled'

# Execute the real permission-change branch with inert OS/binary boundaries.
$permissionSwitch = $tree.Find({ param($node) $node -is [Management.Automation.Language.SwitchStatementAst] }, $true)
$permissionClause = @($permissionSwitch.Clauses | Where-Object { $_.Item1.Extent.Text -like "*'Approve', 'Revoke'*" })
if ($permissionClause.Count -ne 1) { throw 'Permission-change branch not found uniquely' }
$permissionChange = [scriptblock]::Create(($permissionClause[0].Item2.Statements | ForEach-Object { $_.Extent.Text }) -join "`n")
function Assert-ProtectedTree { param($Path, [switch]$Confidential) }
function Stop-OwnedService { $script:actions.Add('stop'); Set-Service -Name $ServiceName -StartupType Disabled }
function Disable-NetFirewallRule { param($DisplayName, $ErrorAction) $script:actions.Add('firewall-off') }
function Get-Service {
    param($Name)
    $service = [pscustomobject]@{StartType='Automatic'; Status='Running'}
    Add-Member -InputObject $service -MemberType ScriptMethod -Name WaitForStatus -Value {
        param($Status, $Timeout)
        $script:actions.Add('wait')
    }
    return $service
}
$Action = 'Revoke'
$PeerIds = @('FirstPeer')
$InstallDir = 'SyntheticInstall'
$StateDir = 'SyntheticStorage'
$Executable = {
    param($Mode)
    if ($Mode -eq '--revoke') {
        $script:actions.Add('revoke')
        $global:LASTEXITCODE = 0
        ConvertTo-Json -InputObject $script:remaining -Compress
    } elseif ($Mode -eq '--can-start') {
        $script:actions.Add('can-start')
        $global:LASTEXITCODE = $script:activationCode
    } else { throw 'Unexpected executable mode' }
}
foreach ($code in @(0, 1, 2)) {
    $script:activationCode = $code
    $script:remaining = @('SecondPeer')
    $script:actions.Clear()
    . $permissionChange | Out-Null
    $expected = if ($code -eq 0) {
        'stop;startup:Disabled;firewall-off;revoke;firewall-off;can-start;metadata:SecondPeer;metadata:SyntheticPeer;firewall;startup:Automatic;start;wait'
    } else { 'stop;startup:Disabled;firewall-off;revoke;firewall-off;can-start;metadata:SecondPeer;metadata:SyntheticPeer;firewall-off' }
    if (($script:actions -join ';') -cne $expected) {
        throw "Disabled or unavailable runtime prevented removal or restarted authority: $($script:actions -join ';')"
    }
}
foreach ($code in @(0, 1)) {
    $script:remaining = @()
    $script:activationCode = $code
    $script:actions.Clear()
    . $permissionChange | Out-Null
    if (($script:actions -join ';') -cne 'stop;startup:Disabled;firewall-off;revoke;firewall-off;can-start;clear-metadata;metadata:SyntheticPeer;clear-ApprovedPairings;firewall-off') {
        throw 'Last revocation did not leave the runtime disabled'
    }
}
Write-Output 'PASS five runtime revocation cases; actual manager branch, synthetic boundaries'

# Install restores a surviving grant on upgrade only when the build may start it.
function New-Item { param($Path, [switch]$Force) $script:actions.Add('registry-key') }
function Get-ApprovedPeerAddresses { param($Path, $Ids) $script:actions.Add('addresses:' + ($Ids -join ',')); return @('192.0.2.10') }
function Enable-ApprovedPeerFirewall { param($Addresses) $script:actions.Add('firewall:' + ($Addresses -join ',')) }
$script:scope = '{"source_settings":"C:\\Users\\synthetic\\settings.json","peer_ids":["FirstPeer"],"granted_ids":["FirstPeer","DormantPeer"]}'
$script:scopeCode = 0
$script:retireCode = 0
$script:retire = '{"kept":["FirstPeer"],"retired":[]}'
$Executable = {
    param($Mode)
    if ($Mode -eq '--can-start') {
        $script:actions.Add('can-start')
        $global:LASTEXITCODE = $script:activationCode
    } elseif ($Mode -eq '--firewall-scope') {
        $script:actions.Add('scope')
        $global:LASTEXITCODE = $script:scopeCode
        $script:scope
    } elseif ($Mode -eq '--retire') {
        $script:actions.Add('retire')
        $global:LASTEXITCODE = $script:retireCode
        $script:retire
    } else { throw 'Unexpected executable mode' }
}
$PreparedFile = 'SyntheticPrepared'
$script:prepared = 'Automatic'
$script:waitFails = $false
function Get-Content { param($LiteralPath, [switch]$Raw) return $script:prepared }
function Remove-Item { param($LiteralPath, [switch]$Force) $script:actions.Add('clear-prepared') }
function Get-Service {
    param($Name)
    $service = [pscustomobject]@{StartType='Automatic'; Status='Running'}
    Add-Member -InputObject $service -MemberType ScriptMethod -Name WaitForStatus -Value {
        param($Status, $Timeout)
        $script:actions.Add('wait')
        if ($script:waitFails) { throw 'Synthetic start timeout' }
    }
    return $service
}
function Stop-OwnedService { $script:actions.Add('stop'); if ($script:waitFails) { throw 'Synthetic stop of a starting service' } }
$cases = @(
    @{ Name='restored'; Exists=$true; Prepared='Automatic'; Code=0; ScopeCode=0; Result='running';
       Actions='clear-prepared;retire;can-start;scope;metadata:FirstPeer,DormantPeer;clear-ApprovedPairings;addresses:FirstPeer;firewall:192.0.2.10;startup:Automatic;start;wait' },
    @{ Name='no grant'; Exists=$false; Prepared='Automatic'; Code=0; ScopeCode=0; Result='none'; Actions='' },
    @{ Name='unticked or disabled before'; Exists=$true; Prepared='Disabled'; Code=0; ScopeCode=0; Result='kept-off';
       Actions='clear-prepared;retire' },
    @{ Name='unticked now'; Exists=$true; Prepared='Automatic'; Code=0; ScopeCode=0; Result='kept-off'; KeepOff=$true;
       Actions='clear-prepared;retire' },
    @{ Name='old approvals'; Exists=$true; Prepared='Automatic'; Code=0; ScopeCode=0; Result='approve-again';
       Retire='{"kept":[],"retired":["FirstPeer"]}';
       Actions='clear-prepared;retire;clear-metadata;clear-ApprovedPairings;metadata:FirstPeer,SyntheticPeer' },
    @{ Name='old approvals while off'; Exists=$true; Prepared='Disabled'; Code=0; ScopeCode=0; Result='approve-again';
       Retire='{"kept":[],"retired":[]}';
       Actions='clear-prepared;retire;clear-metadata;clear-ApprovedPairings;metadata:SyntheticPeer' },
    @{ Name='approvals unreadable'; Exists=$true; Prepared='Automatic'; Code=0; ScopeCode=0; Result='stopped'; RetireCode=1;
       Actions='clear-prepared;retire;startup:Disabled;stop;firewall-off' },
    @{ Name='build may not start'; Exists=$true; Prepared='Automatic'; Code=1; ScopeCode=0; Result='stopped';
       Actions='clear-prepared;retire;can-start' },
    @{ Name='scope refused'; Exists=$true; Prepared='Automatic'; Code=0; ScopeCode=1; Result='stopped';
       Actions='clear-prepared;retire;can-start;scope;startup:Disabled;stop;firewall-off' },
    @{ Name='start timed out'; Exists=$true; Prepared='Automatic'; Code=0; ScopeCode=0; Result='stopped'; WaitFails=$true;
       Actions='clear-prepared;retire;can-start;scope;metadata:FirstPeer,DormantPeer;clear-ApprovedPairings;addresses:FirstPeer;firewall:192.0.2.10;startup:Automatic;start;wait;startup:Disabled;stop;firewall-off' }
)
foreach ($case in $cases) {
    $script:exists = $case.Exists
    $script:prepared = $case.Prepared
    $script:activationCode = $case.Code
    $script:scopeCode = $case.ScopeCode
    $script:waitFails = [bool]$case.WaitFails
    $script:retireCode = [int]$case.RetireCode
    $script:retire = if ($case.Retire) { $case.Retire } else { '{"kept":["FirstPeer"],"retired":[]}' }
    $KeepOff = [bool]$case.KeepOff
    $script:actions.Clear()
    $result = Restore-InstalledGrant
    if ($result -ne $case.Result -or ($script:actions -join ';') -cne $case.Actions) {
        throw "Upgrade restore case '$($case.Name)' returned $result with $($script:actions -join ';')"
    }
}
$script:exists = $true
$script:prepared = 'Automatic'
$script:waitFails = $false
$KeepOff = $false
$script:retireCode = 0
$script:retire = '{"kept":["DormantPeer"],"retired":[]}'
$script:activationCode = 0
$script:scopeCode = 0
$script:scope = '{"source_settings":"C:\\Users\\synthetic\\settings.json","peer_ids":[],"granted_ids":["DormantPeer"]}'
$script:actions.Clear()
$result = Restore-InstalledGrant
if ($result -ne 'stopped' -or ($script:actions -join ';') -cne 'clear-prepared;retire;can-start;scope;metadata:DormantPeer;clear-ApprovedPairings') {
    throw "An upgrade with no effective pin returned $result with $($script:actions -join ';')"
}
Write-Output 'PASS eleven upgrade restore cases; approval kept, no start unless Automatic before, capable and effective; a stuck start ends Disabled'

# The real Prepare branch records the start type before it stops the service.
$prepareClause = @($permissionSwitch.Clauses | Where-Object { $_.Item1.Extent.Text -ceq "'Prepare'" })
if ($prepareClause.Count -ne 1) { throw 'Prepare branch not found uniquely' }
$prepare = [scriptblock]::Create(($prepareClause[0].Item2.Statements | ForEach-Object { $_.Extent.Text }) -join "`n")
function Set-ProtectedDirectory { param($Path) }
function Set-ProtectedFile { param($Path) }
function Stop-OwnedService { $script:actions.Add('stop') }
$PreparedFile = Join-Path ([IO.Path]::GetTempPath()) ('q17-prepared-' + [guid]::NewGuid() + '.txt')
try {
    foreach ($type in @('Automatic', 'Disabled')) {
        function Get-Service { param($Name, $ErrorAction) return [pscustomobject]@{StartType=$type; Status='Running'} }
        $script:actions.Clear()
        . $prepare | Out-Null
        if ([IO.File]::ReadAllText($PreparedFile) -cne $type -or $script:saved -cne $type -or ($script:actions -join ';') -cne 'stop') {
            throw "Prepare did not record $type before stopping"
        }
        $KeepOff = $true
        . $prepare | Out-Null
        $KeepOff = $false
        if ([IO.File]::ReadAllText($PreparedFile) -cne 'Disabled' -or $script:saved -cne 'Disabled') {
            throw 'Prepare did not record that the service stays off'
        }
    }
} finally { [IO.File]::Delete($PreparedFile) }
Write-Output 'PASS four prepare cases; the earlier start type, or staying off, is recorded before the stop'
