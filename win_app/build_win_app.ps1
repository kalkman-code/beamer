# Builds Beamer.exe in a new folder and prints it as "Build folder: <path>". Later steps take that path.
#   dist\  Beamer.exe, BeamerDropHelper.exe, BeamerShell.dll, BeamerSecure\ and any Setup
#   work\  PyInstaller's work folders, the audio helper, Opus, the viewer runtime and the source receipt
# tools\run_folder.ps1 chooses where the folders go. With -Release it also builds
# Beamer-Setup-<version>.exe with Inno Setup from a clean commit, and copies it to
# ..\..\docs\beamer-releases\<version>\, which must not hold one yet.
#
# Release route (G7): the full module loop takes hours, so it never runs inside the signing window.
#   1. Unsigned, on the frozen build SHA in a clean worktree, before anyone signs in to SimplySign:
#        pwsh -File win_app\build_win_app.ps1 -Qualify <fresh dir>
#      It prepares .venv and the dependencies exactly as -Release does, runs every module through
#      tools\fast_beta_windows_qualify.ps1, writes <fresh dir>\qualification.json only when all pass, and
#      builds and signs nothing. The receipt records the SHA, interpreter and pip freeze, so only the
#      same worktree and venv accept it.
#   2. Signing window: pwsh -File win_app\build_win_app.ps1 -Release -QualificationReceipt <fresh dir>\qualification.json
#      This skips the loop (Assert-BeamerQualificationReceipt re-checks SHA, venv and every module log)
#      and goes straight to building and signing.
# -PrivateTest -Unsigned -PrivateSetup builds an unsigned Setup named Beamer-Setup-<version>-private.exe
# into the build folder's dist\ (Inno /DPrivateTest) for install and upgrade checks before go-day
# (G8). It is never a release asset: the stage script refuses any -private file and any unsigned Setup.
# -PrivateTest -Unsigned -RigPointer builds an app that accepts the marked software pointer moves in
# tools\rig_ui\. Every other build is refused if its packaged app carries the mark.
param([switch]$Release, [switch]$PrivateSetup, [string]$Qualify, [switch]$ExperimentalSecureDesktop, [switch]$WithoutSecureDesktop, [switch]$Unsigned, [switch]$PrivateTest, [string]$KnownFailingModules, [string]$WinRTWheelhouse, [string]$QualificationReceipt, [switch]$CheckPython, [string]$ModulesFile, [string]$Since, [switch]$CoreFlow, [switch]$RigPointer)

$ErrorActionPreference = 'Stop'
$BuildFolder = $null
trap {
    if ($BuildFolder) { Complete-BeamerRunFolder $BuildFolder -Failed }
    break
}
if ($RigPointer -and ($Release -or $Qualify -or $QualificationReceipt -or -not ($PrivateTest -and $Unsigned))) {
    throw '-RigPointer builds only an unsigned private test app: use it with -PrivateTest -Unsigned'
}
if ($Qualify -and ($Release -or $PrivateSetup -or $PrivateTest -or $Unsigned -or $QualificationReceipt -or $KnownFailingModules -or $ModulesFile -or $Since -or $CoreFlow -or $CheckPython)) {
    throw '-Qualify runs the full unsigned module loop on its own; give it no other mode'
}
# Published installers carry the secure desktop service.
if ($Release -and -not $WithoutSecureDesktop) { $ExperimentalSecureDesktop = [switch]$true }
if ($WithoutSecureDesktop) { $ExperimentalSecureDesktop = [switch]$false }
if ($PrivateTest -and $Release) {
    throw 'Private test mode cannot build a release installer'
}
if ($PrivateTest -and -not $Unsigned) {
    throw 'Private test mode requires -Unsigned'
}
if ($PrivateSetup -and -not ($PrivateTest -and $Unsigned)) {
    throw '-PrivateSetup builds only an unsigned private Setup: add -PrivateTest -Unsigned'
}
# The private Setup is for install, upgrade and service checks, so it carries the service as releases do.
if ($PrivateSetup -and -not $WithoutSecureDesktop) { $ExperimentalSecureDesktop = [switch]$true }
if ($KnownFailingModules -and $QualificationReceipt) {
    throw 'Qualification receipts cannot be combined with known failing modules'
}
if ($KnownFailingModules -and -not ($PrivateTest -and $Unsigned)) {
    throw 'Known failing modules are accepted only for an unsigned private build'
}
if ($Release -and ($ModulesFile -or $Since -or $CoreFlow)) {
    throw '-Release runs all test modules and cannot use -ModulesFile, -Since or -CoreFlow'
}
if ($QualificationReceipt -and ($ModulesFile -or $Since -or $CoreFlow)) {
    throw 'A qualification receipt replaces the whole test loop and cannot be combined with -ModulesFile, -Since or -CoreFlow'
}
if ($CoreFlow -and ($ModulesFile -or $Since)) {
    throw '-CoreFlow cannot be combined with -ModulesFile or -Since'
}
if (-not ($CheckPython -or $Qualify -or $Release -or $ModulesFile -or $Since -or $CoreFlow -or $QualificationReceipt)) {
    throw 'Non-release Windows builds require -Since or -ModulesFile'
}
if ($ModulesFile) { $ModulesFile = (Resolve-Path -LiteralPath $ModulesFile).Path }
if ($KnownFailingModules) { $KnownFailingModules = (Resolve-Path -LiteralPath $KnownFailingModules).Path }

# Windows PowerShell 5.1 turns a native command's stderr into an error record, and with the
# preference above a pip upgrade notice or unittest's own progress -- both ordinary stderr --
# aborts the build with NativeCommandError. Merging with 2>&1 is not enough; the preference has
# to be relaxed for the call itself, which this does inside a function so it stays local. Every
# call checks $LASTEXITCODE afterwards, which survives the function, so nothing is lost.
function Invoke-Native {
    param([Parameter(Mandatory = $true)][scriptblock]$Command)
    while (($freeGiB = (Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory / 1MB) -lt 3) {
        Write-Output ('MEMORY_WAIT free={0:N2} GiB required=3 GiB' -f $freeGiB)
        Start-Sleep -Seconds 15
    }
    $ErrorActionPreference = 'Continue'
    & $Command
}

function Invoke-TestModule {
    param([string]$Name, [string[]]$TestArguments)
    Invoke-BeamerTestModule -Source $ProjectDir -Python (Join-Path $ScriptDir '.venv/Scripts/python.exe') -Output (Join-Path $WorkDir 'tests') -Name $Name -TestArguments $TestArguments
    $script:TestExitCode = $script:BeamerTestExitCode
}

. "$PSScriptRoot/build_signing.ps1"
. "$PSScriptRoot/python_pin.ps1"
. "$PSScriptRoot/../tools/fast_beta_windows_tests.ps1"
. "$PSScriptRoot/../tools/run_folder.ps1"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
if (-not $ScriptDir) { $ScriptDir = Get-Location }
Set-Location $ScriptDir
$ProjectDir = Split-Path -Parent $ScriptDir
$env:PYTHONPATH = @($ScriptDir, $ProjectDir, (Join-Path $ScriptDir 'tests')) -join [IO.Path]::PathSeparator

# -CheckPython proves the pin without signing, installing or building.
if ($CheckPython) {
    Assert-BeamerBuildPython (Join-Path $ScriptDir '.venv\Scripts\python.exe')
    return
}

$TestModules = @(if ($QualificationReceipt -or $Qualify) {
    # The final candidate's one full run, already recorded: its receipt stands in for the loop.
} elseif ($Release) {
    Get-BeamerTestModules $ProjectDir
} else {
    Get-BeamerSelectedTestModules -Source $ProjectDir -ModulesFile $ModulesFile -Since $Since
})
if (-not ($QualificationReceipt -or $Qualify)) {
    Write-Output 'Selected Windows test modules:'
    $TestModules | ForEach-Object { Write-Output $_.name }
}
Assert-BeamerBuildPython (Join-Path $ScriptDir '.venv\Scripts\python.exe')

$BuildCommit = Resolve-BeamerCommit -Source $ProjectDir -Ref HEAD
if (-not $BuildCommit) { throw 'Cannot identify the Windows build commit' }

if ($Release) {
    # docs\ is not part of the build and changes independently of it; anything else uncommitted
    # would ship code that no commit records.
    $Dirty = git -C $ProjectDir status --porcelain -- . ':(exclude)docs'
    if ($Dirty) { throw 'Uncommitted changes outside docs\ - commit them so the release matches a commit' }
}
if ($Release -or $PrivateSetup) {
    $Iscc = Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'
    if (-not (Test-Path $Iscc)) { throw "Inno Setup 6 is not installed at $Iscc" }
}

$Version = (Get-Content (Join-Path $ProjectDir 'VERSION') -Raw).Trim()
$SetupName = if ($PrivateSetup) { "Beamer-Setup-$Version-private.exe" } else { "Beamer-Setup-$Version.exe" }
$ReleaseDir = [IO.Path]::GetFullPath((Join-Path $ProjectDir "..\docs\beamer-releases\$Version"))
$ReleasedSetup = Join-Path $ReleaseDir $SetupName
if ($Release -and (Test-Path -LiteralPath $ReleasedSetup)) { throw "$ReleasedSetup already exists; move it away first" }
# -Qualify builds nothing, so it selects no signer.
$SignTool = if ($Qualify) { $null } else { Get-BeamerSignTool -Version $Version -Unsigned:$Unsigned -PrivateTest:$PrivateTest }

$Python = Get-Command python -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source
if (-not $Python) { throw 'Python was not found on PATH' }

if (-not $Qualify) {
    $BuildFolder = New-BeamerRunFolder -Label 'windows-build' -Fallback (Join-Path $ScriptDir 'build')
    $DistDir = Join-Path $BuildFolder 'dist'
    $WorkDir = Join-Path $BuildFolder 'work'
    New-Item -ItemType Directory -Path $DistDir, $WorkDir | Out-Null
    $env:PYINSTALLER_CONFIG_DIR = Join-Path $WorkDir 'pyinstaller'
    Write-Output "Build folder: $BuildFolder"
}

if (-not (Test-Path .venv\Scripts\python.exe)) {
    Invoke-Native { & $Python -m venv .venv }
    if ($LASTEXITCODE -ne 0) { throw 'Virtual environment creation failed' }
}

$PipArguments = @('install', '-r', 'requirements-win.txt')
if (-not $WinRTWheelhouse) { $WinRTWheelhouse = $env:BEAMER_WINRT_WHEELHOUSE }
if ($WinRTWheelhouse) {
    if (-not (Test-Path -LiteralPath $WinRTWheelhouse -PathType Container)) {
        throw "WinRT wheelhouse not found: $WinRTWheelhouse"
    }
    $WheelRoot = (Resolve-Path -LiteralPath $WinRTWheelhouse).Path
    $WheelPaths = @(
        "winrt_runtime-3.2.1-$BeamerPythonTag-$BeamerPythonTag-win_amd64.whl",
        "winrt_windows_foundation-3.2.1-$BeamerPythonTag-$BeamerPythonTag-win_amd64.whl",
        "winrt_windows_media_control-3.2.1-$BeamerPythonTag-$BeamerPythonTag-win_amd64.whl"
    ) | ForEach-Object { Join-Path $WheelRoot $_ }
    $MissingWheels = @($WheelPaths | Where-Object { -not (Test-Path -LiteralPath $_ -PathType Leaf) })
    if ($MissingWheels) { throw "Required CPython $BeamerPythonPin ($BeamerPythonTag) WinRT wheel missing: $($MissingWheels -join ', ')" }
    $WheelInstallArguments = @('install', '--no-index', '--no-deps', '--force-reinstall') + $WheelPaths
    Invoke-Native { & .\.venv\Scripts\python.exe -m pip @WheelInstallArguments }
    if ($LASTEXITCODE -ne 0) { throw 'WinRT wheel installation failed' }
}
Invoke-Native { & .\.venv\Scripts\python.exe -m pip @PipArguments }
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed' }
# The per-module loop below runs core's server tests too; build.spec excludes these from Beamer.exe.
Invoke-Native { & .\.venv\Scripts\python.exe -m pip install -r (Join-Path $ProjectDir 'core\tests\requirements.txt') }
if ($LASTEXITCODE -ne 0) { throw 'Test dependency installation failed' }

if ($Qualify) {
    $QualifyOutput = [IO.Path]::GetFullPath($Qualify)
    Invoke-Native { & (Join-Path $ProjectDir 'tools\fast_beta_windows_qualify.ps1') -Source $ProjectDir -Python (Join-Path $ScriptDir '.venv\Scripts\python.exe') -Output $QualifyOutput }
    if ($LASTEXITCODE -ne 0) { throw "Qualification failed; see $QualifyOutput" }
    Write-Output "QUALIFIED $BuildCommit receipt $(Join-Path $QualifyOutput 'qualification.json')"
    Write-Output "Next, in the signing window: pwsh -File win_app\build_win_app.ps1 -Release -QualificationReceipt $(Join-Path $QualifyOutput 'qualification.json')"
    return
}

$FailedModules = @()
# Native adapters retain process-global GUI state, so each module needs a fresh interpreter.
if ($QualificationReceipt) {
    Assert-BeamerQualificationReceipt -Source $ProjectDir -Python (Join-Path $ScriptDir '.venv/Scripts/python.exe') -Receipt $QualificationReceipt
    Write-Output "QUALIFICATION_REUSED $QualificationReceipt"
} else {
    foreach ($TestModule in $TestModules) {
        Invoke-TestModule $TestModule.name $TestModule.arguments
        if ($TestExitCode -ne 0) { $FailedModules += $TestModule.name }
    }
}
# A private unsigned build may name the modules its line already fails (one per line, as this loop
# names them); any other failure still stops the build. A listed module that passes is only reported,
# since some of them fail on a busy clipboard or a missing desktop session rather than on the code.
if ($KnownFailingModules) {
    $Known = @(Get-Content -LiteralPath $KnownFailingModules | ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith('#') })
    $Unexpected = @($FailedModules | Where-Object { $Known -notcontains $_ })
    if ($Unexpected.Count) { throw "Windows tests failed outside the known failures: $($Unexpected -join ', ')" }
    $Passing = @($TestModules.name | Where-Object { $_ -in $Known -and $_ -notin $FailedModules })
    if ($Passing.Count) { Write-Warning "Known failing modules that passed this time: $($Passing -join ', ')" }
    if ($FailedModules.Count) { Write-Warning "Private build over known failing modules: $($FailedModules -join ', ')" }
} elseif ($FailedModules.Count) { throw "Windows tests failed: $($FailedModules -join ', ')" }

Invoke-Native { & (Join-Path $ProjectDir 'native\beamto_windows\build.ps1') -OutputDir $DistDir }
if ($LASTEXITCODE -ne 0) { throw 'Beam to shell extension build failed' }
if (-not (Test-Path (Join-Path $DistDir 'BeamerShell.dll'))) { throw 'Beam to shell extension was not built.' }
Sign-BeamerArtifact (Join-Path $DistDir 'BeamerShell.dll')

$OpusOutput = Join-Path $WorkDir 'opus'
Invoke-Native { & (Join-Path $ProjectDir 'tools\audio_follow\build_windows_opus.ps1') -OutputDirectory $OpusOutput -Python (Join-Path $ScriptDir '.venv\Scripts\python.exe') }
if ($LASTEXITCODE -ne 0) { throw 'Path-mapped Opus build failed' }
$env:BEAMER_AUDIO_OPUS_LIBRARY = Join-Path $OpusOutput 'opus.dll'

# build.spec refuses to package without the native audio helper while audio follow is enabled.
$AudioHelper = Join-Path $WorkDir 'audio\windows_audio.exe'
New-Item -ItemType Directory -Path (Split-Path -Parent $AudioHelper) | Out-Null
Invoke-Native { & cmd.exe /d /c call (Join-Path $ProjectDir 'tools\audio_follow\build_windows_audio.cmd') $AudioHelper }
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $AudioHelper)) { throw 'Native audio helper build failed' }
Sign-BeamerArtifact $AudioHelper
$env:BEAMER_AUDIO_WINDOWS_HELPER = $AudioHelper

$RuntimeOutput = Join-Path $WorkDir 'headless-viewer-runtime'
$RuntimeBuilder = Join-Path $ProjectDir 'native\headless_viewer_win\qualification\build-runtime.ps1'
Invoke-Native { & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $RuntimeBuilder -OutputDirectory $RuntimeOutput }
if ($LASTEXITCODE -ne 0) { throw 'The native headless viewer runtime failed to build or stage' }
$env:BEAMER_HEADLESS_RUNTIME_DIR = $RuntimeOutput

# The commit count, as on the Mac; build.spec writes it into each executable's file version.
Set-BeamerBuildNumber $ProjectDir
Write-BeamerSourceReceipt -ProjectDir $ProjectDir -Directory (Join-Path $WorkDir 'receipt')

$RigPointerArguments = @(if ($RigPointer) { '--'; '--rig-pointer' })
Invoke-Native { & .\.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm --distpath $DistDir --workpath (Join-Path $WorkDir 'app') build.spec @RigPointerArguments }
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed' }

$Output = Join-Path $DistDir 'Beamer.exe'
Assert-BeamerVersionResource $Output $Version
Assert-BeamerVersionResource (Join-Path $DistDir 'BeamerDropHelper.exe') $Version
Assert-BeamerRigPointer -ProjectDir $ProjectDir -Python (Join-Path $ScriptDir '.venv\Scripts\python.exe') -Path $Output -Expected:$RigPointer
Sign-BeamerArtifact $Output
Sign-BeamerArtifact (Join-Path $DistDir 'BeamerDropHelper.exe')
Write-Output "Built $Output"

if ($ExperimentalSecureDesktop) {
    Invoke-Native { & .\.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm --distpath $DistDir --workpath (Join-Path $WorkDir 'secure') secure_build.spec }
    if ($LASTEXITCODE -ne 0) { throw 'Secure desktop PyInstaller build failed' }
    Assert-BeamerVersionResource (Join-Path $DistDir 'BeamerSecure\BeamerSecure.exe') $Version
    Assert-BeamerRigPointer -ProjectDir $ProjectDir -Python (Join-Path $ScriptDir '.venv\Scripts\python.exe') -Path (Join-Path $DistDir 'BeamerSecure\BeamerSecure.exe')
    $SecureVersionFile = Join-Path $DistDir 'BeamerSecure\_internal\VERSION'
    if (-not (Test-Path -LiteralPath $SecureVersionFile -PathType Leaf) -or
        ([string](Get-Content -LiteralPath $SecureVersionFile -Raw -ErrorAction Stop)).Trim() -cne $Version) {
        throw "BeamerSecure must bundle VERSION with the value $Version"
    }
    # A SYSTEM service loads every one of these; none may ship unsigned (no-op for private unsigned builds).
    foreach ($Binary in Get-ChildItem (Join-Path $DistDir 'BeamerSecure') -Recurse -File -Include *.exe, *.dll, *.pyd) {
        Sign-BeamerArtifact $Binary.FullName
    }
}

if ($Release -or $PrivateSetup) {
    # Stage and Authenticode-sign the shipped PowerShell scripts outside the git tree so
    # domain-joined PCs with Group Policy ExecutionPolicy=AllSigned can run Setup and
    # Secure desktop management (no-op for unsigned private builds).
    $SignedScriptsDir = Join-Path $WorkDir 'scripts'
    New-Item -ItemType Directory -Path $SignedScriptsDir | Out-Null
    foreach ($ScriptName in @('Manage-SecureDesktop.ps1', 'Install-Maintenance.ps1', 'Invoke-InstallMaintenance.ps1', 'Get-InstallDirectory.ps1')) {
        $StagedScript = Join-Path $SignedScriptsDir $ScriptName
        Copy-Item -LiteralPath (Join-Path $ScriptDir $ScriptName) -Destination $StagedScript -Force
        Sign-BeamerArtifact $StagedScript
    }
    $IsccArgs = @("/O$DistDir", "/DDistDir=$DistDir", "/DSignedScriptsDir=$SignedScriptsDir")
    if ($PrivateSetup) { $IsccArgs += '/DPrivateTest' }
    if ($SignTool) {
        # Same signtool line as Sign-BeamerArtifact. Inno Setup turns $q into a quote and $f into the
        # quoted file it signs; literal quotes here would be re-quoted on the way to ISCC.
        $IsccArgs += '/DSignInstaller'
        $IsccArgs += '/Sbeamer=$q' + $SignTool + '$q sign /sha1 EA6F2A81A84E49D31FF7965A50D7DE771601DA0A /tr http://time.certum.pl /td sha256 /fd sha256 $f'
    }
    if ($ExperimentalSecureDesktop) { $IsccArgs += '/DSecureDesktop=1' }
    $IsccArgs += 'Beamer-Setup.iss'
    & $Iscc @IsccArgs
    if ($LASTEXITCODE -ne 0) { throw 'Inno Setup failed' }
    $Setup = Join-Path $DistDir $SetupName
    if (-not (Test-Path -LiteralPath $Setup -PathType Leaf)) { throw "Inno Setup did not write $Setup" }
    # ISCC already signed Setup and its uninstaller through /Sbeamer: verify, never sign twice (G6).
    Assert-BeamerSignedArtifact $Setup
    if ($PrivateSetup) { Write-Output "Built unsigned private Setup $Setup from $BuildCommit (not a release asset)" }
    else {
        New-Item -ItemType Directory -Path $ReleaseDir -Force | Out-Null
        if (Test-Path -LiteralPath $ReleasedSetup) { throw "$ReleasedSetup already exists; the new Setup is $Setup" }
        Copy-Item -LiteralPath $Setup -Destination $ReleasedSetup
        Write-Output "Released $ReleasedSetup from $BuildCommit"
    }
}

if ((Resolve-BeamerCommit -Source $ProjectDir -Ref HEAD) -cne $BuildCommit) {
    throw 'HEAD changed during the Windows build'
}
$BuildDirectory = Join-Path $ScriptDir 'build'
New-Item -ItemType Directory -Force -Path $BuildDirectory | Out-Null
$LastBuilt = Join-Path $BuildDirectory 'last-built.txt'
$TemporaryStamp = Join-Path $BuildDirectory ("last-built.$([guid]::NewGuid()).tmp")
[IO.File]::WriteAllText($TemporaryStamp, $BuildCommit)
if ([IO.File]::Exists($LastBuilt)) {
    [IO.File]::Replace($TemporaryStamp, $LastBuilt, [NullString]::Value)
} else {
    [IO.File]::Move($TemporaryStamp, $LastBuilt)
}
Complete-BeamerRunFolder $BuildFolder
