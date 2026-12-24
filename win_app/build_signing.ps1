function Get-BeamerSignTool {
    param(
        [Parameter(Mandatory = $true)][string]$Version,
        [switch]$Unsigned,
        [switch]$PrivateTest
    )
    $PrivateVersion = $Version -match '-(preview|alpha|beta)\.\d+$'
    $script:BeamerPrivateUnsigned = $false
    if ($PrivateTest -and -not $Unsigned) {
        throw 'Private test mode requires -Unsigned'
    }
    if ($Unsigned -and -not $PrivateVersion -and -not $PrivateTest) {
        throw 'Unsigned builds are restricted to private previews, alphas and betas'
    }
    $script:BeamerPrivateUnsigned = [bool]$Unsigned
    if ($Unsigned) {
        Write-Host "Windows signing: explicitly unsigned private build $Version."
        return $null
    }

    $Certificate = Get-ChildItem Cert:\CurrentUser\My |
        Where-Object Thumbprint -eq 'EA6F2A81A84E49D31FF7965A50D7DE771601DA0A' |
        Select-Object -First 1
    if (-not $Certificate) {
        throw 'The Certum signing certificate is required for Windows builds unless an unsigned private preview, alpha or beta was selected.'
    }
    if (-not $Certificate.HasPrivateKey) {
        throw 'The Certum signing certificate has no associated private key.'
    }
    $Tool = Get-Command signtool.exe -ErrorAction SilentlyContinue |
        Select-Object -First 1 -ExpandProperty Source
    if (-not $Tool) {
        $SdkBin = Join-Path ${env:ProgramFiles(x86)} 'Windows Kits\10\bin'
        $Tool = Get-ChildItem "$SdkBin\*\x64\signtool.exe" -ErrorAction SilentlyContinue |
            Sort-Object { [version]$_.Directory.Parent.Name } -Descending |
            Select-Object -First 1 -ExpandProperty FullName
    }
    if (-not $Tool) { throw 'Certum certificate is present, but Windows SDK SignTool is missing' }
    return $Tool
}

function Sign-BeamerArtifact {
    param([Parameter(Mandatory = $true)][string]$Path)
    if (-not $SignTool) {
        if ($script:BeamerPrivateUnsigned) { return }
        throw "Windows signing is required but no SignTool was selected: $Path"
    }
    Invoke-Native { & $SignTool sign /sha1 EA6F2A81A84E49D31FF7965A50D7DE771601DA0A /tr http://time.certum.pl /td sha256 /fd sha256 $Path }
    if ($LASTEXITCODE -ne 0) { throw "Certum signing failed: $Path" }
    Invoke-Native { & $SignTool verify /pa /v /tw $Path }
    if ($LASTEXITCODE -ne 0) { throw "Authenticode verification failed: $Path" }
}

# Verify only, for an artefact something else already signed: ISCC signs Setup through /Sbeamer, so it
# is not sent to the cloud key a second time (G6). A private unsigned build must stay unsigned.
function Assert-BeamerSignedArtifact {
    param([Parameter(Mandatory = $true)][string]$Path)
    if (-not $SignTool) {
        if ($script:BeamerPrivateUnsigned) {
            if ((Get-AuthenticodeSignature -LiteralPath $Path).Status -ne 'NotSigned') { throw "A private unsigned build produced a signed file: $Path" }
            return
        }
        throw "Windows signing is required but no SignTool was selected: $Path"
    }
    Invoke-Native { & $SignTool verify /pa /v /tw $Path }
    if ($LASTEXITCODE -ne 0) { throw "Authenticode verification failed: $Path" }
    $Signature = Get-AuthenticodeSignature -LiteralPath $Path
    if ($Signature.Status -ne 'Valid' -or $Signature.SignerCertificate.Thumbprint -ne 'EA6F2A81A84E49D31FF7965A50D7DE771601DA0A') {
        throw "Not signed by the Certum release certificate: $Path"
    }
}

# Mac and Linux builds carry SOURCE_SHA(.json); Windows logged "build dev source unknown" without it
# (G2). Written from the commit being built and the build number Set-BeamerBuildNumber read, into the
# build directory (never the source tree), and handed to build.spec / build_portable.spec, which bundle
# it as SOURCE_SHA.json beside VERSION for kvm_bridge_win._source_receipt. Call after Set-BeamerBuildNumber.
function Write-BeamerSourceReceipt {
    param([Parameter(Mandatory = $true)][string]$ProjectDir, [Parameter(Mandatory = $true)][string]$Directory)
    $Sha = git -C $ProjectDir rev-parse --verify HEAD
    if ($LASTEXITCODE -ne 0 -or $Sha -cnotmatch '^[0-9a-f]{40}$') { throw 'The source receipt commit could not be read from git' }
    $Count = $env:BEAMER_BUILD
    if ($Count -notmatch '^[0-9]+$') { throw 'Set-BeamerBuildNumber must run before Write-BeamerSourceReceipt' }
    New-Item -ItemType Directory -Force -Path $Directory | Out-Null
    $Receipt = Join-Path ([IO.Path]::GetFullPath($Directory)) 'SOURCE_SHA.json'
    $Json = "{`n  `"source_sha`": `"$Sha`",`n  `"build_count`": $Count`n}`n"
    [IO.File]::WriteAllText($Receipt, $Json, (New-Object System.Text.UTF8Encoding $false))
    $env:BEAMER_SOURCE_RECEIPT = $Receipt
    Write-Output "Source receipt: $Sha build $Count"
}

# The update helper reads Beamer.exe's ProductVersion to identify the running app, so no build ships an
# executable whose version resource is missing or stale. $env:BEAMER_BUILD is the commit count build.spec used.
function Set-BeamerBuildNumber([string]$ProjectDir) {
    $env:BEAMER_BUILD = git -C $ProjectDir rev-list --count HEAD
    if ($LASTEXITCODE -ne 0 -or $env:BEAMER_BUILD -notmatch '^[0-9]+$') { throw 'The build number could not be read from git' }
}

function Assert-BeamerVersionResource([string]$Path, [string]$Version) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "PyInstaller did not create $Path" }
    $Info = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($Path)
    if ($Info.ProductVersion -cne $Version -or $Info.FilePrivatePart -ne [int]$env:BEAMER_BUILD) {
        throw "$Path does not carry version $Version build $env:BEAMER_BUILD"
    }
}

function Assert-BeamerRigPointer {
    param([Parameter(Mandatory = $true)][string]$ProjectDir, [Parameter(Mandatory = $true)][string]$Python,
        [Parameter(Mandatory = $true)][string]$Path, [switch]$Expected)
    $Expect = if ($Expected) { 'on' } else { 'off' }
    Invoke-Native { & $Python -B (Join-Path $ProjectDir 'tools\rig_pointer_build.py') $Path --expect $Expect }
    if ($LASTEXITCODE -ne 0) { throw "The software pointer mark in $Path is not $Expect" }
}
