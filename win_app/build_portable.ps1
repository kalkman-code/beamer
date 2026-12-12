# Builds Beamer-Portable-<version>-windows-x64.zip. It stands alone: it builds (or reuses this commit's
# signed) native audio helper itself and bundles a SOURCE_SHA.json receipt. A stable version is signed
# unless -PrivateTest -Unsigned is given, as in build_win_app.ps1.
param([string]$OutputDirectory, [switch]$Unsigned, [switch]$PrivateTest, [switch]$CheckPython)

$ErrorActionPreference = 'Stop'

function Invoke-Native {
    param([Parameter(Mandatory = $true)][scriptblock]$Command)
    $ErrorActionPreference = 'Continue'
    & $Command
}

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$ProjectDir = Split-Path -Parent $ScriptDir
$DistDir = Join-Path $ScriptDir 'dist\portable'
$WorkDir = Join-Path $ScriptDir 'build\portable'
$Payload = Join-Path $DistDir 'Beamer-portable'
$Version = (Get-Content (Join-Path $ProjectDir 'VERSION') -Raw).Trim()
if ($Version -notmatch '^\d+\.\d+\.\d+(?:-[A-Za-z0-9.]+)?$') { throw 'VERSION is not a supported Beamer version' }
. "$PSScriptRoot/python_pin.ps1"
# -CheckPython stops here, so the pin can be proved without signing, installing or building.
Assert-BeamerBuildPython (Join-Path $ScriptDir '.venv\Scripts\python.exe')
if ($CheckPython) { return }
. "$PSScriptRoot/build_signing.ps1"
$SignTool = Get-BeamerSignTool -Version $Version -Unsigned:$Unsigned -PrivateTest:$PrivateTest
if (-not $OutputDirectory) { $OutputDirectory = $DistDir }
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
$Archive = Join-Path $OutputDirectory "Beamer-Portable-$Version-windows-x64.zip"

Push-Location $ScriptDir
try {
    $Python = Join-Path $ScriptDir '.venv\Scripts\python.exe'
    if (-not (Test-Path $Python)) {
        $BootstrapPython = Get-Command python -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source
        if (-not $BootstrapPython) { throw 'Python was not found on PATH' }
        Invoke-Native { & $BootstrapPython -m venv .venv }
        if ($LASTEXITCODE -ne 0) { throw 'Virtual environment creation failed' }
    }
    $Toolchain = @'
import platform, struct, sys
print('Portable build: Python', platform.python_version(), platform.machine())
sys.exit(0 if sys.platform == 'win32' and struct.calcsize('P') == 8 and sys.version_info.releaselevel == 'final' else 'A stable 64-bit Windows Python is required')
'@
    Invoke-Native { & $Python -c $Toolchain }
    if ($LASTEXITCODE -ne 0) { throw 'Unsupported portable build toolchain' }
    Invoke-Native { & $Python -m pip install -r requirements-win.txt }
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed' }
    Invoke-Native { & $Python (Join-Path $ProjectDir 'tools/i18n_extract.py') --check --complete }
    if ($LASTEXITCODE -ne 0) { throw 'Translation qualification failed' }
    Invoke-Native { & $Python -m PyInstaller --version }
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller is unavailable' }
    $OpusOutput = Join-Path $ScriptDir 'build\opus'
    Invoke-Native { & (Join-Path $ProjectDir 'tools\audio_follow\build_windows_opus.ps1') -OutputDirectory $OpusOutput -Python $Python }
    if ($LASTEXITCODE -ne 0) { throw 'Path-mapped Opus build failed' }
    $env:BEAMER_AUDIO_OPUS_LIBRARY = Join-Path $OpusOutput 'opus.dll'
    $RuntimeOutput = Join-Path $ScriptDir 'build\headless-viewer-runtime'
    $RuntimeBuilder = Join-Path $ProjectDir 'native\headless_viewer_win\qualification\build-runtime.ps1'
    Invoke-Native { & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $RuntimeBuilder -OutputDirectory $RuntimeOutput }
    if ($LASTEXITCODE -ne 0) { throw 'The native headless viewer runtime failed to build or stage' }
    $env:BEAMER_HEADLESS_RUNTIME_DIR = $RuntimeOutput

    # build_portable.spec refuses to package without the audio helper while audio follow is enabled
    # (G3). Reuse the one build_win_app.ps1 made only when that build was this exact commit and, for a
    # signed portable, the helper carries the release signature; otherwise build and sign a fresh one.
    $HeadCommit = git -C $ProjectDir rev-parse --verify HEAD
    if ($LASTEXITCODE -ne 0) { throw 'Cannot identify the portable build commit' }
    $SharedHelper = Join-Path $ScriptDir 'build\audio\windows_audio.exe'
    $LastBuilt = Join-Path $ScriptDir 'build\last-built.txt'
    $Reuse = (Test-Path -LiteralPath $SharedHelper -PathType Leaf) -and (Test-Path -LiteralPath $LastBuilt -PathType Leaf) -and
        ((Get-Content -LiteralPath $LastBuilt -Raw).Trim() -ceq $HeadCommit) -and
        -not (git -C $ProjectDir status --porcelain -- . ':(exclude)docs')
    if ($Reuse -and -not $Unsigned) {
        $HelperSignature = Get-AuthenticodeSignature -LiteralPath $SharedHelper
        $Reuse = $HelperSignature.Status -eq 'Valid' -and $HelperSignature.SignerCertificate.Thumbprint -eq 'EA6F2A81A84E49D31FF7965A50D7DE771601DA0A'
    }
    if ($Reuse) {
        $AudioHelper = $SharedHelper
        Write-Output "Audio helper: reusing $AudioHelper from build_win_app.ps1 at $HeadCommit"
    } else {
        $AudioHelper = Join-Path $WorkDir 'audio\windows_audio.exe'
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $AudioHelper) | Out-Null
        if (Test-Path -LiteralPath $AudioHelper) { Remove-Item -LiteralPath $AudioHelper -Force }
        Invoke-Native { & cmd.exe /d /c (Join-Path $ProjectDir 'tools\audio_follow\build_windows_audio.cmd') $AudioHelper }
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path $AudioHelper)) { throw 'Native audio helper build failed' }
        Sign-BeamerArtifact $AudioHelper
        Write-Output "Audio helper: built $AudioHelper"
    }
    $env:BEAMER_AUDIO_WINDOWS_HELPER = $AudioHelper

    Set-BeamerBuildNumber $ProjectDir
    Write-BeamerSourceReceipt -ProjectDir $ProjectDir -Directory (Join-Path $WorkDir 'receipt')
    Invoke-Native { & $Python -m PyInstaller --clean --noconfirm --distpath $DistDir --workpath $WorkDir build_portable.spec }
    if ($LASTEXITCODE -ne 0) { throw 'Portable PyInstaller build failed' }
    $Executable = Join-Path $Payload 'Beamer.exe'
    Assert-BeamerVersionResource $Executable $Version
    $BundledReceipt = Join-Path $Payload '_internal\SOURCE_SHA.json'
    if (-not (Test-Path -LiteralPath $BundledReceipt -PathType Leaf) -or
        (Get-Content -LiteralPath $BundledReceipt -Raw | ConvertFrom-Json).source_sha -cne $HeadCommit) {
        throw 'The portable payload does not carry this commit''s SOURCE_SHA.json'
    }
    # As the Setup installs it: beside Beamer.exe, which starts it from there for file drag.
    $DropHelper = Join-Path $Payload 'BeamerDropHelper.exe'
    $BuiltDropHelper = Join-Path $DistDir 'BeamerDropHelper.exe'
    if (-not (Test-Path $BuiltDropHelper)) { throw 'The portable build did not produce BeamerDropHelper.exe' }
    Move-Item $BuiltDropHelper $DropHelper -Force
    Assert-BeamerVersionResource $DropHelper $Version

    Copy-Item (Join-Path $ProjectDir 'LICENSE') (Join-Path $Payload 'LICENSE') -Force
    [IO.File]::WriteAllText((Join-Path $Payload 'Beamer.portable'), '')
    # Licence texts for every distribution PyInstaller actually collected, not a fixed list (G5).
    Invoke-Native { & $Python -I (Join-Path $ProjectDir 'tools\portable_notices.py') $Payload $Executable $DropHelper }
    if ($LASTEXITCODE -ne 0) { throw 'Portable licence collection failed' }

    # A new COLLECT payload contains no settings, pairings, logs, caches or host identity.
    $Unexpected = Get-ChildItem $Payload -Force | Where-Object Name -notin @('Beamer.exe', 'BeamerDropHelper.exe', '_internal', 'Beamer.portable', 'LICENSE', 'licences', 'THIRD-PARTY-NOTICES.txt')
    if ($Unexpected) { throw 'Unexpected files in portable payload' }
    foreach ($Signed in @($Executable, $DropHelper)) {
        if ($Unsigned) {
            if ((Get-AuthenticodeSignature $Signed).Status -ne 'NotSigned') { throw 'The private portable candidate must be unsigned' }
        } else {
            Sign-BeamerArtifact -Path $Signed
        }
    }
    New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
    Compress-Archive -Path $Payload -DestinationPath $Archive -Force
    if ($Unsigned) { Write-Output "Built unsigned private portable candidate: $Archive" }
    else { Write-Output "Built signed portable release: $Archive" }
    Write-Output "SHA256: $((Get-FileHash $Archive -Algorithm SHA256).Hash.ToLowerInvariant())"
}
finally {
    Pop-Location
}
