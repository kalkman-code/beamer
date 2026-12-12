param(
    [Parameter(Mandatory = $true)][string]$BuildDirectory,
    [Parameter(Mandatory = $true)][string]$OutputDirectory,
    [string]$GStreamerRoot = (Join-Path $env:LOCALAPPDATA 'Programs\gstreamer\1.0\msvc_x86_64')
)

$ErrorActionPreference = 'Stop'
$dumpbin = Get-Command dumpbin.exe -ErrorAction Stop | Select-Object -First 1 -ExpandProperty Source
$viewer = Join-Path $BuildDirectory 'headless-viewer.dll'
$phoneVideo = Join-Path $BuildDirectory 'phone-video-gst.dll'
$pluginRoot = Join-Path $GStreamerRoot 'lib\gstreamer-1.0'
$binRoot = Join-Path $GStreamerRoot 'bin'
$scanner = Join-Path $GStreamerRoot 'libexec\gstreamer-1.0\gst-plugin-scanner.exe'
# The output belongs to this checkout, so two worktrees' builds never replace each other's runtime.
$repository = Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$expectedOutput = [IO.Path]::GetFullPath((Join-Path $repository 'win_app\build\headless-viewer-runtime'))
$resolvedOutput = [IO.Path]::GetFullPath($OutputDirectory)
$markerPath = Join-Path $resolvedOutput '.beamer-headless-viewer-runtime'
if ($resolvedOutput -ne $expectedOutput) {
    throw "The staged runtime output must be this checkout's dedicated directory: $expectedOutput"
}
$plugins = @('gstapp.dll', 'gstd3d11.dll', 'gstvideoparsersbad.dll')
foreach ($optional in @('gstmediafoundation.dll', 'gstvideoconvertscale.dll', 'gstvideorate.dll', 'gstcoreelements.dll')) {
    if (Test-Path (Join-Path $pluginRoot $optional)) { $plugins += $optional }
}
if (-not (Test-Path $viewer)) { throw "Native viewer library is missing: $viewer" }
foreach ($plugin in $plugins) {
    if (-not (Test-Path (Join-Path $pluginRoot $plugin))) { throw "Required GStreamer plugin is missing: $plugin" }
}
if (-not (Test-Path $scanner)) { throw "GStreamer plugin scanner is missing: $scanner" }

$resolved = @{}
$pending = [System.Collections.Generic.Queue[string]]::new()
foreach ($plugin in $plugins) { $pending.Enqueue((Join-Path $pluginRoot $plugin)) }
$pending.Enqueue($scanner)
$pending.Enqueue($viewer)
if (Test-Path $phoneVideo) { $pending.Enqueue($phoneVideo) }
while ($pending.Count -gt 0) {
    $path = $pending.Dequeue()
    $key = [IO.Path]::GetFileName($path).ToLowerInvariant()
    if ($resolved.ContainsKey($key)) { continue }
    $resolved[$key] = $path
    $output = & $dumpbin /nologo /dependents $path 2>$null
    if ($LASTEXITCODE -ne 0) { throw "Could not inspect native dependency imports: $path" }
    foreach ($line in $output) {
        if ($line -notmatch '^\s+([A-Za-z0-9_.+-]+\.dll)\s*$') { continue }
        $name = $Matches[1]
        if ($resolved.ContainsKey($name.ToLowerInvariant())) { continue }
        $candidate = Join-Path $binRoot $name
        if (Test-Path $candidate) { $pending.Enqueue($candidate) }
    }
}

if (Test-Path -LiteralPath $resolvedOutput) {
    if (-not (Test-Path -LiteralPath $markerPath) -or
        (Get-Content -LiteralPath $markerPath -Raw).Trim() -ne 'Beamer headless viewer runtime') {
        throw 'Refusing to replace a directory without the Beamer runtime marker.'
    }
    Remove-Item -LiteralPath $resolvedOutput -Recurse -Force
}
$runtimeBin = Join-Path $OutputDirectory 'gst-bin'
$runtimePlugins = Join-Path $OutputDirectory 'gst-plugins'
$runtimeLicences = Join-Path $OutputDirectory 'Licences\GStreamer'
New-Item $runtimeBin, $runtimePlugins, $runtimeLicences -ItemType Directory -Force | Out-Null
Set-Content -LiteralPath $markerPath -Value 'Beamer headless viewer runtime' -NoNewline
Copy-Item $viewer (Join-Path $OutputDirectory 'headless-viewer.dll')
if (Test-Path $phoneVideo) { Copy-Item $phoneVideo (Join-Path $OutputDirectory 'phone-video-gst.dll') }
foreach ($plugin in $plugins) {
    Copy-Item (Join-Path $pluginRoot $plugin) $runtimePlugins
}
Copy-Item $scanner $runtimeBin
foreach ($entry in $resolved.Values) {
    if ((Split-Path $entry -Parent) -eq $pluginRoot -or $entry -eq $scanner -or $entry -eq $viewer -or $entry -eq $phoneVideo) { continue }
    Copy-Item $entry $runtimeBin
}
$licenceRoot = Join-Path $GStreamerRoot 'share\licenses'
if (-not (Test-Path $licenceRoot) -or -not (Get-ChildItem $licenceRoot -File -Recurse | Select-Object -First 1)) {
    throw 'Upstream GStreamer licence files are missing from the MSVC runtime.'
}
Copy-Item $licenceRoot\* $runtimeLicences -Recurse -Force
$manifest = Join-Path $OutputDirectory 'gstreamer-runtime-files.txt'
$resolved.Values | ForEach-Object { [IO.Path]::GetFileName($_) } | Sort-Object -Unique |
    Set-Content -Path $manifest -Encoding utf8
Write-Output "Staged $($resolved.Count) GStreamer dependency DLLs and $($plugins.Count) plugins."
