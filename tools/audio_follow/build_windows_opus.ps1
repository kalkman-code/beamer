param(
    [Parameter(Mandatory = $true)][string]$OutputDirectory,
    [Parameter(Mandatory = $true)][string]$Python
)

$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath($OutputDirectory)
New-Item -ItemType Directory -Force -Path $root | Out-Null
$archive = Join-Path $root 'opus-1.6.1.tar.gz'
if (-not (Test-Path -LiteralPath $archive)) {
    & $Python -I -c "import sys, urllib.request; urllib.request.urlretrieve('https://downloads.xiph.org/releases/opus/opus-1.6.1.tar.gz', sys.argv[1])" $archive
    if ($LASTEXITCODE -ne 0) { throw 'Opus source download failed' }
}
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant() -ne '6ffcb593207be92584df15b32466ed64bbec99109f007c82205f0194572411a1') {
    throw 'Opus source checksum differs from the upstream 1.6.1 release'
}
& "$env:SystemRoot/System32/tar.exe" -xf $archive -C $root
if ($LASTEXITCODE -ne 0) { throw 'Opus source extraction failed' }
$source = Join-Path $root 'opus-1.6.1'
$build = Join-Path $root 'build'
$cmake = Get-Command cmake.exe -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source
if (-not $cmake) {
    $cmake = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\2022\BuildTools\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe'
}
if (-not (Test-Path -LiteralPath $cmake)) { throw 'CMake is required to build Opus' }
# MSVC receives CMake's forward-slash source filenames, including hardening's __FILE__ strings.
$mappedRoot = $root.Replace('\', '/')
$settings = Join-Path $root 'compiler-flags.cmake'
[IO.File]::WriteAllText($settings, "set(CMAKE_C_FLAGS [[/experimental:deterministic `"/pathmap:$mappedRoot=./opus`"]] CACHE STRING `"`")`n")
& $cmake -C $settings -S $source -B $build -G 'Visual Studio 17 2022' -A x64 -DOPUS_BUILD_SHARED_LIBRARY=ON -DOPUS_BUILD_TESTING=OFF -DOPUS_BUILD_PROGRAMS=OFF
if ($LASTEXITCODE -ne 0) { throw 'Opus CMake configuration failed' }
& $cmake --build $build --config Release --parallel 4
if ($LASTEXITCODE -ne 0) { throw 'Opus compilation failed' }
$library = Join-Path $build 'Release\opus.dll'
if (-not (Test-Path -LiteralPath $library)) { throw 'Opus build did not produce opus.dll' }
& $Python -I -c "from pathlib import Path; import sys; data=Path(sys.argv[1]).read_bytes().lower().replace(b'\\', b'/'); root=sys.argv[2].lower().replace('\\', '/').encode(); sys.exit('Opus DLL still embeds build paths' if root in data else 0)" $library $root
if ($LASTEXITCODE -ne 0) { throw 'Opus compiler path mapping failed' }
Copy-Item -LiteralPath $library -Destination (Join-Path $root 'opus.dll') -Force
Write-Output "Built path-mapped Opus 1.6.1: $root/opus.dll"
Write-Output "SHA256: $((Get-FileHash -LiteralPath (Join-Path $root 'opus.dll')).Hash.ToLowerInvariant())"
