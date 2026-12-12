param(
    [Parameter(Mandatory = $true)][string]$Python,
    [string[]]$Modules = @('test_mobile_page', 'test_files', 'test_clipboard_view', 'test_clipboard_privacy',
                         'test_desktop_context_ui', 'test_pairing_window', 'test_mobile_polish_geometry')
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
Set-Location (Join-Path $repo 'win_app')
$env:PYTHONPATH = "$(Join-Path $repo 'win_app');$repo;$(Join-Path $repo 'win_app/tests')"
$env:QT_QPA_PLATFORM = 'offscreen'
$env:PYTHONDONTWRITEBYTECODE = '1'
Write-Output "M1 source: $(git -C $repo rev-parse HEAD)"
foreach ($scale in @('1', '1.5', '2')) {
    $env:QT_SCALE_FACTOR = $scale
    foreach ($module in $Modules) {
        Write-Output "M1 scale=$scale module=$module"
        & $Python -m unittest $module
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
}
