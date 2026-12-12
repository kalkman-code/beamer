param(
    [Parameter(Mandatory = $true)][string]$SigningScript,
    [Parameter(Mandatory = $true)][ValidateSet(
        'stable-missing-certificate', 'stable-missing-tool', 'stable-signing-failure',
        'stable-success', 'private-unsigned', 'stable-unsigned-rejected',
        'stable-public-only-certificate', 'stable-verification-failure',
        'stable-private-test', 'private-test-requires-unsigned',
        'setup-verify-only', 'setup-wrong-signer', 'private-setup-stays-unsigned', 'source-receipt')][string]$Scenario
)

$ErrorActionPreference = 'Stop'
$script:MockCertificate = $false
$script:MockHasPrivateKey = $true
$script:MockSignTool = $false
$script:MockNativeExitCodes = @(0, 0)
$script:MockNativeCalls = 0
$script:MockNativeScripts = @()
[Environment]::SetEnvironmentVariable('ProgramFiles(x86)', '/tmp', 'Process')

function Get-ChildItem {
    [CmdletBinding()]
    param([Parameter(Position = 0)][string]$Path)
    if ($Path -eq 'Cert:\CurrentUser\My') {
        if ($script:MockCertificate) {
            return [pscustomobject]@{
                Thumbprint = 'EA6F2A81A84E49D31FF7965A50D7DE771601DA0A'
                HasPrivateKey = $script:MockHasPrivateKey
            }
        }
        return
    }
    return
}

function Get-Command {
    [CmdletBinding()]
    param([Parameter(Position = 0)][string]$Name)
    if ($script:MockSignTool -and $Name -eq 'signtool.exe') {
        return [pscustomobject]@{ Source = 'mock-signtool.exe' }
    }
    return
}

$script:MockSignature = [pscustomobject]@{ Status = 'Valid'; SignerCertificate = [pscustomobject]@{ Thumbprint = 'EA6F2A81A84E49D31FF7965A50D7DE771601DA0A' } }
function Get-AuthenticodeSignature {
    param([string]$LiteralPath, [Parameter(Position = 0)][string]$FilePath)
    return $script:MockSignature
}

function Invoke-Native {
    param([Parameter(Mandatory = $true)][scriptblock]$Command)
    $script:MockNativeCalls++
    $script:MockNativeScripts += $Command.ToString()
    $global:LASTEXITCODE = $script:MockNativeExitCodes[$script:MockNativeCalls - 1]
}

. $SigningScript

switch ($Scenario) {
    'stable-missing-certificate' {
        try { $null = Get-BeamerSignTool -Version '1.6.0' }
        catch { if ($_.Exception.Message -match 'certificate.*required|signing certificate') { exit 0 }; throw }
        throw 'Stable signing unexpectedly accepted a missing certificate.'
    }
    'stable-missing-tool' {
        $script:MockCertificate = $true
        try { $null = Get-BeamerSignTool -Version '1.6.0' }
        catch { if ($_.Exception.Message -match 'SignTool.*missing') { exit 0 }; throw }
        throw 'Stable signing unexpectedly accepted a missing SignTool.'
    }
    'stable-public-only-certificate' {
        $script:MockCertificate = $true
        $script:MockHasPrivateKey = $false
        try { $null = Get-BeamerSignTool -Version '1.6.0' }
        catch { if ($_.Exception.Message -match 'no associated private key') { exit 0 }; throw }
        throw 'Stable signing unexpectedly accepted a certificate without a private key.'
    }
    'stable-signing-failure' {
        $script:MockCertificate = $true
        $script:MockSignTool = $true
        $script:MockNativeExitCodes = @(1, 0)
        $SignTool = Get-BeamerSignTool -Version '1.6.0'
        try { Sign-BeamerArtifact -Path 'mock-artifact.exe' }
        catch { if ($_.Exception.Message -match 'signing failed') { exit 0 }; throw }
        throw 'Stable signing unexpectedly accepted a failed SignTool operation.'
    }
    'stable-verification-failure' {
        $script:MockCertificate = $true
        $script:MockSignTool = $true
        $script:MockNativeExitCodes = @(0, 1)
        $SignTool = Get-BeamerSignTool -Version '1.6.0'
        try { Sign-BeamerArtifact -Path 'mock-artifact.exe' }
        catch { if ($_.Exception.Message -match 'verification failed') { exit 0 }; throw }
        throw 'Stable signing unexpectedly accepted a failed signature verification.'
    }
    'stable-success' {
        $script:MockCertificate = $true
        $script:MockSignTool = $true
        $SignTool = Get-BeamerSignTool -Version '1.6.0'
        Sign-BeamerArtifact -Path 'mock-artifact.exe'
        if ($script:MockNativeCalls -ne 2) { throw "Expected sign and verify calls; got $script:MockNativeCalls." }
        if ($script:MockNativeScripts[0] -notmatch '\bsign\b' -or $script:MockNativeScripts[1] -notmatch '\bverify\b') {
            throw 'Stable success did not request signing followed by signature verification.'
        }
    }
    'private-unsigned' {
        $SignTool = Get-BeamerSignTool -Version '1.6.0-beta.28' -Unsigned
        if ($null -ne $SignTool) { throw 'An explicit private unsigned build unexpectedly selected a signer.' }
        Sign-BeamerArtifact -Path 'mock-artifact.exe'
        if ($script:MockNativeCalls -ne 0) { throw 'An explicit private unsigned build invoked SignTool.' }
    }
    'stable-unsigned-rejected' {
        try { $null = Get-BeamerSignTool -Version '1.6.0' -Unsigned }
        catch { if ($_.Exception.Message -match 'restricted to private') { exit 0 }; throw }
        throw 'Stable signing unexpectedly accepted explicit unsigned mode.'
    }
    'stable-private-test' {
        $SignTool = Get-BeamerSignTool -Version '1.6.0' -Unsigned -PrivateTest
        if ($null -ne $SignTool) { throw 'Private test unexpectedly selected a signer.' }
        Sign-BeamerArtifact -Path 'mock-artifact.exe'
        if ($script:MockNativeCalls -ne 0) { throw 'Private test invoked SignTool.' }
    }
    'private-test-requires-unsigned' {
        try { $null = Get-BeamerSignTool -Version '1.6.0' -PrivateTest }
        catch { if ($_.Exception.Message -match 'requires -Unsigned') { exit 0 }; throw }
        throw 'Private test accepted implicit signing mode.'
    }
    'setup-verify-only' {
        $script:MockCertificate = $true
        $script:MockSignTool = $true
        $script:MockNativeExitCodes = @(0)
        $SignTool = Get-BeamerSignTool -Version '1.6.0'
        Assert-BeamerSignedArtifact -Path 'mock-setup.exe'
        if ($script:MockNativeCalls -ne 1 -or $script:MockNativeScripts[0] -notmatch '\bverify\b' -or $script:MockNativeScripts[0] -match '\bsign\b') {
            throw 'Setup verification must verify once and never sign again.'
        }
    }
    'setup-wrong-signer' {
        $script:MockCertificate = $true
        $script:MockSignTool = $true
        $script:MockNativeExitCodes = @(0)
        $script:MockSignature = [pscustomobject]@{ Status = 'Valid'; SignerCertificate = [pscustomobject]@{ Thumbprint = '0000000000000000000000000000000000000000' } }
        $SignTool = Get-BeamerSignTool -Version '1.6.0'
        try { Assert-BeamerSignedArtifact -Path 'mock-setup.exe' }
        catch { if ($_.Exception.Message -match 'Certum release certificate') { exit 0 }; throw }
        throw 'Setup verification accepted another signer.'
    }
    'private-setup-stays-unsigned' {
        $SignTool = Get-BeamerSignTool -Version '1.6.0' -Unsigned -PrivateTest
        $script:MockSignature = [pscustomobject]@{ Status = 'NotSigned'; SignerCertificate = $null }
        Assert-BeamerSignedArtifact -Path 'mock-setup.exe'
        $script:MockSignature = [pscustomobject]@{ Status = 'Valid'; SignerCertificate = $null }
        try { Assert-BeamerSignedArtifact -Path 'mock-setup.exe' }
        catch { if ($_.Exception.Message -match 'produced a signed file') { exit 0 }; throw }
        throw 'A private unsigned Setup check accepted a signed file.'
    }
    'source-receipt' {
        $Repo = Join-Path ([IO.Path]::GetTempPath()) ("receipt-" + [guid]::NewGuid())
        New-Item -ItemType Directory -Path $Repo | Out-Null
        try {
            git -C $Repo init -q
            git -C $Repo -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m one
            $Sha = git -C $Repo rev-parse HEAD
            $env:BEAMER_BUILD = '4242'
            $null = Write-BeamerSourceReceipt -ProjectDir $Repo -Directory (Join-Path $Repo 'build/receipt')
            $ReceiptPath = $env:BEAMER_SOURCE_RECEIPT
            $Receipt = Get-Content -LiteralPath $ReceiptPath -Raw | ConvertFrom-Json
            if ((Split-Path -Leaf $ReceiptPath) -ne 'SOURCE_SHA.json') { throw 'The receipt must be named SOURCE_SHA.json for kvm_bridge_win.' }
            if ($Receipt.source_sha -ne $Sha -or $Receipt.build_count -ne 4242) { throw "Unexpected receipt: $($Receipt | ConvertTo-Json -Compress)" }
            $Bytes = [IO.File]::ReadAllBytes($ReceiptPath)
            if ($Bytes[0] -eq 0xEF) { throw 'The receipt must not start with a BOM.' }
            $env:BEAMER_BUILD = 'dev'
            try { $null = Write-BeamerSourceReceipt -ProjectDir $Repo -Directory (Join-Path $Repo 'build/receipt') }
            catch { if ($_.Exception.Message -match 'Set-BeamerBuildNumber must run') { exit 0 }; throw }
            throw 'The receipt accepted a missing build number.'
        } finally {
            Remove-Item -LiteralPath $Repo -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}
