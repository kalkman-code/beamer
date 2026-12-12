param(
    [Parameter(Mandatory = $true)][string]$Source,
    [Parameter(Mandatory = $true)][string]$Python,
    [Parameter(Mandatory = $true)][string]$Output
)

$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/fast_beta_windows_tests.ps1"
$Source = (Resolve-Path -LiteralPath $Source).Path
$Python = (Resolve-Path -LiteralPath $Python).Path
$Output = [IO.Path]::GetFullPath($Output)
if (Test-Path -LiteralPath $Output) { throw 'Use a fresh qualification output directory' }
$identity = Get-BeamerQualificationIdentity $Source $Python
$modules = @(Get-BeamerTestModules $Source)
if ($modules.Count -eq 0) { throw 'Qualification module inventory is empty' }
New-Item -ItemType Directory -Path $Output | Out-Null
New-Item -ItemType Directory -Path (Join-Path $Output 'logs') | Out-Null
$timer = [Diagnostics.Stopwatch]::StartNew()
$results = @()
foreach ($module in $modules) {
    $relativeLog = "logs/$($module.name).log"
    $log = Join-Path $Output $relativeLog
    $script:BeamerTestExitCode = $null
    Invoke-BeamerTestModule -Source $Source -Python $Python -Output $Output -Name $module.name -TestArguments $module.arguments *> $log
    if ($null -eq $script:BeamerTestExitCode -or $script:BeamerTestExitCode -ne 0) { throw "Qualification failed: $($module.name); log: $log" }
    $counts = Get-BeamerQualificationCounts $log
    $results += [pscustomobject]@{ name = $module.name; exit_code = 0; cases = $counts.cases; skipped = $counts.skipped; log = $relativeLog; log_sha256 = (Get-FileHash -LiteralPath $log -Algorithm SHA256).Hash.ToLowerInvariant() }
}
$after = Get-BeamerQualificationIdentity $Source $Python
if (($identity | ConvertTo-Json -Depth 4 -Compress) -ne ($after | ConvertTo-Json -Depth 4 -Compress)) {
    throw 'Qualification source, interpreter, dependencies or module inventory changed during the run'
}
$proof = [ordered]@{
    schema = 1
    state = 'passed'
    source_sha = $identity.source_sha
    python_sha256 = $identity.python_sha256
    freeze_sha256 = $identity.freeze_sha256
    modules = $identity.modules
    module_count = $modules.Count
    case_count = ($results | Measure-Object -Property cases -Sum).Sum
    skipped_count = ($results | Measure-Object -Property skipped -Sum).Sum
    results = $results
    elapsed_seconds = [Math]::Round($timer.Elapsed.TotalSeconds, 3)
    completed_utc = [DateTime]::UtcNow.ToString('o')
}
$receipt = Join-Path $Output 'qualification.json'
[IO.File]::WriteAllText($receipt, ($proof | ConvertTo-Json -Depth 6), [Text.UTF8Encoding]::new($false))
Assert-BeamerQualificationReceipt -Source $Source -Python $Python -Receipt $receipt
[ordered]@{ receipt = $receipt; module_count = $proof.module_count; case_count = $proof.case_count; skipped_count = $proof.skipped_count; elapsed_seconds = $proof.elapsed_seconds } | ConvertTo-Json -Compress
