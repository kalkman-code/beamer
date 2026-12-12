$BeamerCoreFlowModules = @(
    'test_pairing.py'                 # Windows pairing beacon and code lifecycle.
    'core.test_pairing_v3.py'         # Authenticated pairing exchange and retries.
    'test_qtcross.py'                 # Windows crossing controls and map navigation.
    'core.test_crossing_e2e.py'       # Round trips across displays and peers.
    'test_input_ownership.py'         # Windows key ownership and disconnect cleanup.
    'core.test_responder_input.py'    # Receiving, acknowledging and injecting input.
    'test_settings_behaviour.py'     # Saving and reloading settings through the Windows adapter.
)

function Get-BeamerTestModules {
    param([string]$Source)
    foreach ($module in (Get-ChildItem (Join-Path $Source 'win_app/tests') -Filter 'test_*.py' | Sort-Object Name)) {
        if ($module.Name -eq 'test_core.py') {
            foreach ($core in (Get-ChildItem (Join-Path $Source 'core/tests') -Filter 'test_*.py' | Sort-Object Name)) {
                [pscustomobject]@{ name = "core.$($core.Name)"; path = "core/tests/$($core.Name)"; arguments = @('discover', '-s', (Join-Path $Source 'core/tests'), '-t', $Source, '-p', $core.Name, '-v') }
            }
        } else {
            [pscustomobject]@{ name = $module.Name; path = "win_app/tests/$($module.Name)"; arguments = @('discover', '-s', 'tests', '-p', $module.Name, '-v') }
        }
    }
}

function Resolve-BeamerCommit {
    param([string]$Source, [string]$Ref)
    $ErrorActionPreference = 'Continue'
    $sha = & git -C $Source rev-parse --verify --quiet --end-of-options "${Ref}^{commit}" 2>$null
    if ($LASTEXITCODE -eq 0 -and $sha -cmatch '^[0-9a-f]{40}$') { $sha }
}

function Get-BeamerInstallBuildScope {
    param([string]$Source, [string]$ModulesFile, [string]$Since)
    if ($ModulesFile) { return @{ Parameters = @{ ModulesFile = $ModulesFile } } }
    if ($Since) { return @{ Parameters = @{ Since = $Since } } }

    $stamp = Join-Path $Source 'win_app/build/last-built.txt'
    if (-not (Test-Path -LiteralPath $stamp -PathType Leaf)) {
        return @{ Parameters = @{ CoreFlow = $true }; Reason = 'last-built.txt is missing' }
    }

    $sha = ([string](Get-Content -LiteralPath $stamp -Raw -ErrorAction SilentlyContinue)).Trim()
    if ($sha -cmatch '^[0-9a-f]{40}$' -and (Resolve-BeamerCommit -Source $Source -Ref $sha) -ceq $sha) {
        return @{ Parameters = @{ Since = $sha } }
    }
    return @{ Parameters = @{ CoreFlow = $true }; Reason = 'last-built.txt does not identify a commit in this repository' }
}

function Get-BeamerChangedPythonPaths {
    param([string]$Source, [string]$Since)
    $commit = Resolve-BeamerCommit -Source $Source -Ref $Since
    if (-not $commit) { throw "Unknown Git commit or ref for -Since: $Since" }
    $tracked = & git -C $Source -c core.quotePath=false diff --no-relative --name-only --no-renames $commit -- '*.py'
    if ($LASTEXITCODE -ne 0) { throw "Cannot read Git changes since $Since" }
    $untracked = & git -C $Source -c core.quotePath=false ls-files --others --exclude-standard -- '*.py'
    if ($LASTEXITCODE -ne 0) { throw 'Cannot list untracked Python files' }
    @($tracked) + @($untracked) | Where-Object { $_ } | Sort-Object -CaseSensitive -Unique
}

function Get-BeamerModuleMentionPatterns {
    param([string]$Path)
    $importPath = $Path -creplace '\.py$', '' -creplace '/__init__$', ''
    if ($importPath -cnotmatch '^[\p{L}_]\w*(/[\p{L}_]\w*)*$') { return }
    $names = @(($importPath -replace '/', '.'))
    foreach ($prefix in @('win_app/tests/', 'win_app/')) {
        if ($importPath.StartsWith($prefix, [StringComparison]::Ordinal)) {
            $names += $importPath.Substring($prefix.Length) -replace '/', '.'
        }
    }
    foreach ($name in $names) {
        '(?<![\w.])' + [regex]::Escape($name) + '(?!\w)'
        $dot = $name.LastIndexOf('.')
        if ($dot -ge 0) {
            $package = [regex]::Escape($name.Substring(0, $dot))
            $leaf = [regex]::Escape($name.Substring($dot + 1))
            # Allow preceding names and aliases in comma lists, including parenthesised imports.
            '(?<!\w)from[ \t]+' + $package + '[ \t]+import[ \t]*(?:\(\s*)?' +
                '(?:\w+(?:[ \t]+as[ \t]+\w+)?[ \t]*,\s*)*' + $leaf + '(?!\w)'
        }
    }
}

function Get-BeamerSelectedTestModules {
    param([string]$Source, [string]$ModulesFile, [string]$Since)
    $modules = @(Get-BeamerTestModules $Source)
    if ($ModulesFile) {
        $selected = @(Get-Content -LiteralPath $ModulesFile -ErrorAction Stop |
            ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith('#') })
        if (-not $selected.Count) { throw "No test modules listed in $ModulesFile" }
    } else {
        $selected = $BeamerCoreFlowModules
    }
    $unknown = @($selected | Where-Object { $_ -cnotin $modules.name } | Select-Object -Unique)
    if ($unknown.Count) { throw "Unknown Windows test modules: $($unknown -join ', ')" }
    if ($ModulesFile -or -not $Since) {
        $modules | Where-Object { $_.name -cin $selected }
        return
    }

    $changed = @(Get-BeamerChangedPythonPaths -Source $Source -Since $Since)
    $patterns = @($changed | ForEach-Object { Get-BeamerModuleMentionPatterns $_ })
    $mentions = $patterns -join '|'
    # This is a direct text scan, so strings and comments can match. It handles sibling relative
    # imports and skips parent-relative imports, transitive dependencies, computed module names
    # and non-Python fixtures.
    $modules | Where-Object {
        $coreTest = $_.path.StartsWith('core/tests/')
        if ($_.name -cin $selected -or $_.path -cin $changed -or
            ($coreTest -and 'win_app/tests/test_core.py' -cin $changed)) {
            $true
        } elseif ($mentions) {
            $package = if ($coreTest) { 'core.tests' } else { 'win_app.tests' }
            $test = [string](Get-Content -LiteralPath (Join-Path $Source $_.path) -Raw -Encoding UTF8)
            $test = $test -creplace '(\bfrom[ \t]+)\.(?=[ \t]+import\b)', ('${1}' + $package)
            $test = $test -creplace '(\bfrom[ \t]+)\.(?=\w)', ('${1}' + $package + '.')
            $test -cmatch $mentions
        }
    }
}

function Invoke-BeamerTestModule {
    param([string]$Source, [string]$Python, [string]$Output, [string]$Name, [string[]]$TestArguments,
        [string]$Runner)
    $testHome = Join-Path $Output "test-homes/$Name"
    $paths = @{
        HOME = $testHome
        USERPROFILE = $testHome
        APPDATA = Join-Path $testHome 'AppData/Roaming'
        LOCALAPPDATA = Join-Path $testHome 'AppData/Local'
        TEMP = Join-Path $testHome 'Temp'
        TMP = Join-Path $testHome 'Temp'
        TMPDIR = Join-Path $testHome 'Temp'
        QT_QPA_PLATFORM = 'offscreen'
        BEAMER_PAIRUI_RENDERS = Join-Path $Output "test-renders/$Name"
        PYTHONPATH = @((Join-Path $Source 'win_app'), $Source, (Join-Path $Source 'win_app/tests')) -join [IO.Path]::PathSeparator
    }
    $saved = @{}
    $location = Get-Location
    try {
        foreach ($key in $paths.Keys) {
            $saved[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
            if ($key -notin @('QT_QPA_PLATFORM', 'PYTHONPATH')) {
                New-Item -ItemType Directory -Force -Path $paths[$key] | Out-Null
            }
            [Environment]::SetEnvironmentVariable($key, $paths[$key], 'Process')
        }
        Set-Location (Join-Path $Source 'win_app')
        while (($freeGiB = (Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory / 1MB) -lt 3) {
            Write-Output ('MEMORY_WAIT free={0:N2} GiB required=3 GiB' -f $freeGiB)
            Start-Sleep -Seconds 15
        }
        Write-Output "TEST_MODULE $Name"
        $ErrorActionPreference = 'Continue'
        if (!$Runner) { $Runner = Join-Path $Source 'scripts/ui_audit/guarded_tests.py' }
        & $Python $Runner @TestArguments
        $script:BeamerTestExitCode = $LASTEXITCODE
    } finally {
        Set-Location $location
        foreach ($key in $saved.Keys) {
            [Environment]::SetEnvironmentVariable($key, $saved[$key], 'Process')
        }
    }
}

function Get-BeamerQualificationTextHash {
    param([string]$Text)
    $hash = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($Text)))).Replace('-', '').ToLowerInvariant() }
    finally { $hash.Dispose() }
}

function Get-BeamerQualificationIdentity {
    param([string]$Source, [string]$Python)
    $sha = & git -C $Source rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or $sha -notmatch '^[0-9a-f]{40}$') { throw 'Cannot identify qualification source' }
    $dirty = & git -C $Source status --porcelain -- . ':(exclude)docs'
    if ($LASTEXITCODE -ne 0 -or $dirty) { throw 'Qualification requires clean source outside docs/' }
    $ErrorActionPreference = 'Continue'
    $freeze = & $Python -I -m pip freeze --all 2>&1
    if ($LASTEXITCODE -ne 0) { throw 'Cannot identify qualification dependencies' }
    $ErrorActionPreference = 'Stop'
    [ordered]@{
        source_sha = [string]$sha
        python_sha256 = (Get-FileHash -LiteralPath $Python -Algorithm SHA256).Hash.ToLowerInvariant()
        freeze_sha256 = Get-BeamerQualificationTextHash ($freeze -join "`n")
        modules = @((Get-BeamerTestModules $Source).name)
    }
}

function Write-BeamerQualificationProgress {
    param([string]$Path, $Results)
    $content = $Results | ConvertTo-Json -Depth 4
    foreach ($attempt in 1..5) {
        try {
            Set-Content -LiteralPath $Path -Value $content -ErrorAction Stop
            return
        } catch [IO.IOException] {
            if (($_.Exception.HResult -band 0xffff) -notin @(32, 33) -or $attempt -eq 5) { throw }
            Start-Sleep -Milliseconds 25
        }
    }
}

function Get-BeamerQualificationCounts {
    param([string]$Log)
    $content = Get-Content -LiteralPath $Log -Raw
    $summaries = [regex]::Matches($content, '(?m)^Ran (\d+) tests? in ')
    if ($summaries.Count -ne 1 -or [int]$summaries[0].Groups[1].Value -lt 1) { throw "Missing or empty unittest summary: $Log" }
    if ($content -cnotmatch '(?m)^OK(?:\s|$)' -or $content -cmatch '(?m)^FAILED(?:\s|$)') { throw "Unittest module did not pass: $Log" }
    $skipped = [regex]::Match($content, '(?m)^OK \([^\r\n]*skipped=(\d+)')
    [ordered]@{ cases = [int]$summaries[0].Groups[1].Value; skipped = $(if ($skipped.Success) { [int]$skipped.Groups[1].Value } else { 0 }) }
}

function Assert-BeamerQualificationReceipt {
    param([string]$Source, [string]$Python, [string]$Receipt)
    $Receipt = (Resolve-Path -LiteralPath $Receipt).Path
    $identity = Get-BeamerQualificationIdentity $Source $Python
    $proof = Get-Content -LiteralPath $Receipt -Raw | ConvertFrom-Json
    if ($proof.schema -ne 1 -or $proof.state -ne 'passed') { throw 'Qualification receipt did not pass' }
    foreach ($field in @('source_sha', 'python_sha256', 'freeze_sha256')) {
        if ($proof.$field -ne $identity[$field]) { throw "Qualification receipt differs: $field" }
    }
    if (($proof.modules -join "`n") -ne ($identity.modules -join "`n") -or $identity.modules.Count -eq 0) {
        throw 'Qualification receipt module inventory differs'
    }
    if (@($proof.results).Count -ne $identity.modules.Count) { throw 'Qualification receipt is missing module results' }
    $receiptRoot = [IO.Path]::GetDirectoryName($Receipt)
    $prefix = $receiptRoot.TrimEnd('\', '/') + [IO.Path]::DirectorySeparatorChar
    $cases = 0
    $skipped = 0
    for ($i = 0; $i -lt $identity.modules.Count; $i++) {
        $result = $proof.results[$i]
        if ($result.name -ne $identity.modules[$i] -or $result.exit_code -ne 0) { throw 'Qualification receipt has an unsuccessful module result' }
        $log = [IO.Path]::GetFullPath((Join-Path $receiptRoot $result.log))
        if (-not $log.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { throw 'Qualification log is outside its receipt directory' }
        if ((Get-FileHash -LiteralPath $log -Algorithm SHA256).Hash.ToLowerInvariant() -ne $result.log_sha256) {
            throw "Qualification log changed: $log"
        }
        $counts = Get-BeamerQualificationCounts $log
        if ($counts.cases -ne $result.cases -or $counts.skipped -ne $result.skipped) { throw "Qualification log counts differ: $log" }
        $cases += $counts.cases
        $skipped += $counts.skipped
    }
    if ($proof.module_count -ne $identity.modules.Count -or $proof.case_count -ne $cases -or $proof.skipped_count -ne $skipped) {
        throw 'Qualification receipt totals differ'
    }
}
