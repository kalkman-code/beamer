param(
    [Parameter(Mandatory = $true)][string]$OutputDirectory,
    [string]$BuildDirectory = "$OutputDirectory-build",
    [string]$GStreamerRoot = (Join-Path $env:LOCALAPPDATA 'Programs\gstreamer\1.0\msvc_x86_64')
)

$ErrorActionPreference = 'Stop'
$source = Split-Path $PSScriptRoot -Parent
$build = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($BuildDirectory)
if (Test-Path -LiteralPath $build) { throw "The viewer build folder already exists; choose a new folder: $build" }
$cmake = Get-Command cmake.exe -ErrorAction SilentlyContinue |
    Select-Object -First 1 -ExpandProperty Source
if (-not $cmake) {
    $cmake = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\2022\BuildTools\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe'
}
if (-not (Test-Path $cmake)) { throw 'CMake is required to build the Windows native viewer.' }
$devcmd = 'C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\Common7\Tools\VsDevCmd.bat'
if (-not (Test-Path $devcmd)) { throw 'Visual Studio Build Tools 2022 are required for the Windows native viewer.' }
if (-not (Test-Path $GStreamerRoot)) { throw 'The GStreamer 1.0 MSVC x64 runtime is required for the Windows viewer build.' }
$env:PATH = (Join-Path $GStreamerRoot 'bin') + ';' + $env:PATH
$envLines = & cmd.exe /d /c "call `"$devcmd`" -arch=x64 >nul && set"
foreach ($line in $envLines) {
    if ($line -match '^([^=]+)=(.*)$') {
        [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2], 'Process')
    }
}
$env:PKG_CONFIG = Join-Path $GStreamerRoot 'bin\pkg-config.exe'
$env:PKG_CONFIG_PATH = Join-Path $GStreamerRoot 'lib\pkgconfig'
if (-not (Test-Path $env:PKG_CONFIG)) { throw 'GStreamer pkg-config is missing from its MSVC runtime.' }
& $cmake -S $source -B $build -G 'NMake Makefiles' -DBHV_BUILD_SMOKE=OFF -DCMAKE_BUILD_TYPE=Release
if ($LASTEXITCODE -ne 0) { throw 'CMake configuration of the Windows viewer failed.' }
& $cmake --build $build --config Release
if ($LASTEXITCODE -ne 0) { throw 'The Windows native viewer failed to compile.' }
$stage = Join-Path $PSScriptRoot 'stage-runtime.ps1'
& $stage -BuildDirectory $build -OutputDirectory $OutputDirectory -GStreamerRoot $GStreamerRoot
if ($LASTEXITCODE -ne 0) { throw 'Staging the Windows viewer runtime failed.' }
