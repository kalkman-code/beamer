param(
    [Parameter(Mandatory)][string]$Source,
    [Parameter(Mandatory)][string]$Python,
    [Parameter(Mandatory)][string]$Output,
    [Parameter(Mandatory)][string]$Helpers,
    [switch]$CaptureOnly,
    [switch]$Contracts
)
$ErrorActionPreference = 'Stop'
if (Test-Path -LiteralPath $Output) { throw 'Immutable wide matrix output already exists' }
$sha = & git -C $Source rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw 'Cannot identify source' }
$dirty = & git -C $Source status --porcelain
if ($LASTEXITCODE -ne 0 -or $dirty) { throw 'Native proof requires clean source' }
$helperSha = & git -C $Helpers rev-parse HEAD
if ($LASTEXITCODE -ne 0 -or $helperSha -ne '72e034fac2e6db988e823471650802cefc6ba4b3') {
    throw 'Maintained helper identity differs'
}
New-Item -ItemType Directory -Path $Output | Out-Null
. "$Source/tools/fast_beta_windows_tests.ps1"
foreach ($key in @('WIDEWIN_PAGES','WIDEWIN_CAPTURE_ONLY','WIDEWIN_WIDTHS','WIDEWIN_APPEARANCES','WIDEWIN_COMPUTERS')) {
    Remove-Item -LiteralPath "Env:$key" -ErrorAction SilentlyContinue
}
$env:WIDEWIN_OUT = "$Output/native"
if ($CaptureOnly) {
    $env:WIDEWIN_PAGES = 'overview,crossing'
    $env:WIDEWIN_CAPTURE_ONLY = '1'
}
[ordered]@{ source_sha = $sha; helper_sha = $helperSha; python = $Python;
    capture_only = [bool]$CaptureOnly; contracts = [bool]$Contracts } |
    ConvertTo-Json | Set-Content -LiteralPath "$Output/source.json"
$arguments = if ($Contracts) { @('test_wide_window.WideWindowContractTests','-v') }
    elseif ($CaptureOnly) { @('test_wide_window.WideWindowTests','-v') }
    else { @('discover','-s','tests','-p','test_wide_window.py','-v') }
Invoke-BeamerTestModule -Source $Source -Python $Python -Output $Output -Name 'test_wide_window.py' -TestArguments $arguments *> "$Output/test_wide_window.py.log"
$result = $script:BeamerTestExitCode
Get-Content -LiteralPath "$Output/test_wide_window.py.log" -Tail 12
Write-Output "WIDE_MATRIX_EXIT $result SOURCE $sha OUTPUT $Output"
exit $result
