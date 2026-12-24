# New-BeamerRunFolder <label> makes a new DD-MM-YYYY-beamer-<label>-XXXXXXXX folder and returns its path.
# The root is BEAMER_RUN_ROOT, then the house scratch folder, then -Fallback, then the temporary folder.
# job-status.md in the folder reads WORKING, then DONE or FAILED.

function Get-BeamerRunRoot {
    param([string]$Fallback)
    if ($env:BEAMER_RUN_ROOT) { return [IO.Path]::GetFullPath($env:BEAMER_RUN_ROOT) }
    $Hub = Join-Path ([Environment]::GetFolderPath('UserProfile')) 'hub'
    foreach ($Name in @('Scratch.noindex', 'Scratch')) {
        $Root = Join-Path $Hub $Name
        if (Test-Path -LiteralPath $Root -PathType Container) { return $Root }
    }
    if ($Fallback) { return [IO.Path]::GetFullPath($Fallback) }
    return [IO.Path]::GetTempPath()
}

function New-BeamerRunFolder {
    param([Parameter(Mandatory = $true)][string]$Label, [string]$Fallback)
    if ($Label -cnotmatch '^[a-z0-9-]+$') { throw "Not a run folder label: $Label" }
    $Root = Get-BeamerRunRoot -Fallback $Fallback
    New-Item -ItemType Directory -Path $Root -Force | Out-Null
    $Today = [TimeZoneInfo]::ConvertTimeBySystemTimeZoneId([DateTime]::UtcNow, 'GMT Standard Time')
    $Folder = Join-Path $Root ('{0:dd-MM-yyyy}-beamer-{1}-{2}' -f $Today, $Label, [guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Path $Folder | Out-Null
    [IO.File]::WriteAllText((Join-Path $Folder 'job-status.md'), "WORKING`n")
    return $Folder
}

function Complete-BeamerRunFolder {
    param([Parameter(Mandatory = $true)][string]$Folder, [switch]$Failed)
    $State = if ($Failed) { 'FAILED' } else { 'DONE' }
    [IO.File]::WriteAllText((Join-Path $Folder 'job-status.md'), "$State`n")
}

# The one folder a build printed as "Build folder: <path>".
function Get-BeamerPrintedBuildFolder {
    param([AllowEmptyCollection()][AllowEmptyString()][string[]]$Lines)
    $Printed = @($Lines | Where-Object { $_ -cmatch '^Build folder: (.+)$' } | ForEach-Object { $_.Substring(14).Trim() })
    if ($Printed.Count -ne 1) { throw "Expected one printed build folder, found $($Printed.Count): $($Printed -join ', ')" }
    return $Printed[0]
}

# The finished build at -Path, or the only one directly inside it.
function Resolve-BeamerBuildFolder {
    param([Parameter(Mandatory = $true)][string]$Path, [ValidateSet('app', 'portable')][string]$Kind = 'app')
    if (-not (Test-Path -LiteralPath $Path -PathType Container)) { throw "Build folder not found: $Path" }
    $Executable = if ($Kind -eq 'portable') { 'dist\Beamer-portable\Beamer.exe' } else { 'dist\Beamer.exe' }
    $Full = (Resolve-Path -LiteralPath $Path).ProviderPath
    $Found = @(@($Full) + @(Get-ChildItem -LiteralPath $Full -Directory | ForEach-Object FullName) |
        Where-Object { Test-Path -LiteralPath (Join-Path $_ $Executable) -PathType Leaf })
    if ($Found.Count -eq 0) { throw "No Beamer $Kind build in $Full" }
    if ($Found.Count -gt 1) { throw "More than one Beamer $Kind build in ${Full}: $($Found -join ', ')" }
    $Status = Join-Path $Found[0] 'job-status.md'
    if (-not (Test-Path -LiteralPath $Status -PathType Leaf) -or (Get-Content -LiteralPath $Status -TotalCount 1) -cne 'DONE') {
        throw "The Beamer $Kind build in $($Found[0]) did not finish"
    }
    return $Found[0]
}
