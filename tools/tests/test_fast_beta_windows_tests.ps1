param([Parameter(Mandatory = $true)][string]$Output)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/../fast_beta_windows_tests.ps1"

function Test-BeamerModuleSelection {
    param([string]$Output)
    $source = Join-Path $Output 'source'
    foreach ($directory in @('win_app/tests', 'core/tests')) {
        New-Item -ItemType Directory -Force -Path (Join-Path $source $directory) | Out-Null
    }
    foreach ($path in @('win_app/tests/test_core.py', 'win_app/tests/test_local.py',
                        'win_app/tests/test_unaffected.py', 'core/tests/test_shared.py')) {
        New-Item -ItemType File -Path (Join-Path $source $path) | Out-Null
    }
    $manifest = Join-Path $Output 'affected-tests.txt'
    Set-Content -LiteralPath $manifest -Value @(' test_local.py ', '# comment', '',
                                              'core.test_shared.py', 'test_local.py')
    $selected = @(Get-BeamerSelectedTestModules -Source $source -ModulesFile $manifest)
    if (($selected.name -join ',') -cne 'core.test_shared.py,test_local.py') {
        throw 'Expected only the listed modules, once each, in runner order'
    }
    foreach ($case in @(
        @{ lines = @('# comment', ''); error = 'No test modules listed' },
        @{ lines = @('test_local.py', 'test_shared.py'); error = 'Unknown Windows test modules' }
    )) {
        Set-Content -LiteralPath $manifest -Value $case.lines
        $reason = ''
        try { $null = Get-BeamerSelectedTestModules -Source $source -ModulesFile $manifest }
        catch { $reason = $_.Exception.Message }
        if (-not $reason.StartsWith($case.error)) { throw "Expected selector error: $($case.error)" }
    }
    Write-Output 'PASS Windows module selection'
}

function Invoke-TestGit {
    param([string]$Source, [string[]]$GitArguments)
    & git -C $Source @GitArguments
    if ($LASTEXITCODE -ne 0) { throw "Test Git command failed: $($GitArguments -join ' ')" }
}

function Test-BeamerSinceSelection {
    param([string]$Output)
    $source = Join-Path $Output 'git-source'
    foreach ($directory in @('win_app/tests', 'core/tests', 'hooks')) {
        New-Item -ItemType Directory -Force -Path (Join-Path $source $directory) | Out-Null
    }
    $files = [ordered]@{
        'win_app/readiness_page.py' = '# Windows source'
        'core/receiver.py' = '# Core source'
        'win_app/tests/ui_fixture.py' = '# Windows fixture'
        'core/tests/fixture.py' = '# Core fixture'
        'win_app/tests/test_core.py' = '# Runner expands this into core tests'
        'win_app/tests/test_local.py' = 'import readiness_page'
        'win_app/tests/test_from_local.py' = 'from readiness_page import Page'
        'win_app/tests/test_mention.py' = 'patch("readiness_page.notify")'
        'win_app/tests/test_edited.py' = '# Directly edited test'
        'win_app/tests/test_unaffected.py' = 'import readiness_page_extra'
        'win_app/tests/test_fixture.py' = 'from ui_fixture import Window'
        'core/tests/test_shared.py' = 'import core.receiver'
        'core/tests/test_from_shared.py' = "from core import (other as alias,`n    receiver)"
        'core/tests/test_other_package.py' = 'import another.receiver'
        'core/tests/test_relative_fixture.py' = 'from . import fixture'
        'core/tests/test_relative_member.py' = 'from .fixture import make_receiver'
    }
    foreach ($module in $BeamerCoreFlowModules) {
        $path = if ($module.StartsWith('core.')) { "core/tests/$($module.Substring(5))" } else { "win_app/tests/$module" }
        $files[$path] = '# Always selected'
    }
    foreach ($file in $files.GetEnumerator()) {
        Set-Content -LiteralPath (Join-Path $source $file.Key) -Value $file.Value -Encoding UTF8
    }
    Invoke-TestGit $source @('init', '--quiet')
    Invoke-TestGit $source @('config', 'user.name', 'Beamer test')
    Invoke-TestGit $source @('config', 'user.email', 'beamer-test@example.invalid')
    Invoke-TestGit $source @('config', 'commit.gpgSign', 'false')
    Invoke-TestGit $source @('config', 'core.hooksPath', 'hooks')
    Invoke-TestGit $source @('add', '--', 'win_app', 'core')
    Invoke-TestGit $source @('commit', '--quiet', '-m', 'Baseline')
    Invoke-TestGit $source @('tag', 'baseline')

    $baseline = Resolve-BeamerCommit -Source $source -Ref baseline
    $clean = @(Get-BeamerSelectedTestModules -Source $source -Since $baseline)
    if (Compare-Object -ReferenceObject $BeamerCoreFlowModules -DifferenceObject $clean.name -CaseSensitive) {
        throw "A clean checkout should select the core-flow set: $($clean.name -join ', ')"
    }

    Add-Content -LiteralPath (Join-Path $source 'win_app/readiness_page.py') -Value '# Committed change'
    Invoke-TestGit $source @('commit', '--quiet', '-am', 'Edit Windows source')
    foreach ($path in @('core/receiver.py', 'win_app/tests/test_edited.py', 'win_app/tests/ui_fixture.py', 'core/tests/fixture.py')) {
        Add-Content -LiteralPath (Join-Path $source $path) -Value '# Working tree change'
    }
    Invoke-TestGit $source @('add', '--', 'core/receiver.py')
    Set-Content -LiteralPath (Join-Path $source 'win_app/tests/test_new.py') -Value '# Untracked test'

    $selected = @(Get-BeamerSelectedTestModules -Source $source -Since baseline)
    $expected = $BeamerCoreFlowModules + @(
        'test_local.py', 'test_from_local.py', 'test_mention.py', 'test_edited.py', 'test_fixture.py', 'test_new.py',
        'core.test_shared.py', 'core.test_from_shared.py', 'core.test_relative_fixture.py', 'core.test_relative_member.py'
    )
    if (Compare-Object -ReferenceObject $expected -DifferenceObject $selected.name -CaseSensitive) {
        throw "Unexpected modules selected since baseline: $($selected.name -join ', ')"
    }
    $manifest = Join-Path $Output 'override.txt'
    Set-Content -LiteralPath $manifest -Value 'test_unaffected.py'
    $override = @(Get-BeamerSelectedTestModules -Source $source -ModulesFile $manifest -Since no-such-ref)
    if (($override.name -join ',') -cne 'test_unaffected.py') { throw 'Expected -ModulesFile to override -Since' }
    try {
        $null = Get-BeamerSelectedTestModules -Source $source -Since no-such-ref
        throw 'Accepted an unknown ref'
    } catch {
        if ($_.Exception.Message -cne 'Unknown Git commit or ref for -Since: no-such-ref') { throw }
    }
    Write-Output 'PASS Windows Git change selection and manifest precedence'

    $scope = Get-BeamerInstallBuildScope -Source $source
    if (-not $scope.Parameters.CoreFlow -or $scope.Reason -ne 'last-built.txt is missing') {
        throw 'Expected installer core-flow fallback for a missing stamp'
    }
    $stamp = Join-Path $source 'win_app/build/last-built.txt'
    New-Item -ItemType Directory (Split-Path -Parent $stamp) | Out-Null
    foreach ($badSha in @(('0' * 40), 'baseline')) {
        Set-Content -LiteralPath $stamp -Value $badSha
        $scope = Get-BeamerInstallBuildScope -Source $source
        if (-not $scope.Parameters.CoreFlow -or $scope.Reason -notlike '*does not identify a commit*') {
            throw 'Expected installer core-flow fallback for an unusable stamp'
        }
    }
    Set-Content -LiteralPath $stamp -Value $baseline
    $scope = Get-BeamerInstallBuildScope -Source $source
    if ($scope.Parameters.Count -ne 1 -or $scope.Parameters.Since -cne $baseline -or $scope.Reason) {
        throw 'Expected a valid last-built SHA to become -Since'
    }
    $scope = Get-BeamerInstallBuildScope -Source $source -Since HEAD
    if ($scope.Parameters.Count -ne 1 -or $scope.Parameters.Since -cne 'HEAD') { throw 'Expected explicit -Since' }
    $scope = Get-BeamerInstallBuildScope -Source $source -ModulesFile $manifest -Since HEAD
    if ($scope.Parameters.Count -ne 1 -or $scope.Parameters.ModulesFile -cne $manifest) {
        throw 'Expected explicit installer -ModulesFile to override -Since'
    }
    Write-Output 'PASS Windows installer scope and core-flow fallback'
}

if (Test-Path -LiteralPath $Output) { throw 'Use a fresh test output directory' }
New-Item -ItemType Directory -Path $Output | Out-Null
Test-BeamerModuleSelection $Output
Test-BeamerSinceSelection $Output
$cases = @(
    @{ name = 'clipboard-diagnostic'; text = "failed to read the Windows clipboard`nok`nRan 34 tests in 0.037s`nOK (skipped=1)`n"; accept = $true; cases = 34; skipped = 1 },
    @{ name = 'singular'; text = "Ran 1 test in 0.001s`nOK`n"; accept = $true; cases = 1; skipped = 0 },
    @{ name = 'failed-with-ok'; text = "Ran 1 test in 0.001s`nOK`nFAILED (failures=1)`n"; accept = $false },
    @{ name = 'lowercase-only'; text = "Ran 1 test in 0.001s`nok`n"; accept = $false },
    @{ name = 'empty'; text = ''; accept = $false },
    @{ name = 'zero'; text = "Ran 0 tests in 0.001s`nOK`n"; accept = $false },
    @{ name = 'duplicate'; text = "Ran 1 test in 0.001s`nOK`nRan 1 test in 0.001s`nOK`n"; accept = $false }
)
foreach ($case in $cases) {
    $log = Join-Path $Output "$($case.name).log"
    [IO.File]::WriteAllText($log, $case.text, [Text.UTF8Encoding]::new($false))
    $accepted = $true
    $LASTEXITCODE = 0
    try { $counts = Get-BeamerQualificationCounts $log }
    catch { $accepted = $false }
    if ($accepted -ne $case.accept) { throw "Unexpected parser verdict: $($case.name)" }
    if ($accepted -and ($counts.cases -ne $case.cases -or $counts.skipped -ne $case.skipped)) {
        throw "Incorrect parser counts: $($case.name)"
    }
    Write-Output "PASS $($case.name)"
}
