$ErrorActionPreference = 'Stop'
$envLines = & cmd.exe /d /c 'call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\Common7\Tools\VsDevCmd.bat" -arch=x64 >nul && set'
foreach ($line in $envLines) {
    if ($line -match '^([^=]+)=(.*)$') {
        [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2], 'Process')
    }
}
$gst = Join-Path $env:LOCALAPPDATA 'Programs\gstreamer\1.0\msvc_x86_64'
$env:PKG_CONFIG = Join-Path $gst 'bin\pkg-config.exe'
$env:PKG_CONFIG_PATH = Join-Path $gst 'lib\pkgconfig'
$source = Split-Path $PSScriptRoot -Parent
$build = Join-Path $env:TEMP 'beamer-headless-viewer-win-build'
$cmake = 'C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe'
& $cmake -S $source -B $build -G 'NMake Makefiles' -DBHV_BUILD_SMOKE=ON
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& $cmake --build $build --verbose
exit $LASTEXITCODE
