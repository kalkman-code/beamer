param(
    [Parameter(Mandatory=$true)][string]$Source,
    [Parameter(Mandatory=$true)][string]$Sha,
    [Parameter(Mandatory=$true)][string]$Log
)
$ErrorActionPreference = 'Stop'
if ((git -C $Source rev-parse HEAD) -ne $Sha) { throw 'Candidate SHA mismatch' }
. (Join-Path $PSScriptRoot 'run_folder.ps1')
Set-Location (Join-Path $Source 'win_app')
& pwsh -NoProfile -File .\build_win_app.ps1 -Release *> $Log
$buildExit = $LASTEXITCODE
"BUILD_EXIT $buildExit" | Add-Content $Log
if ($buildExit -ne 0) { exit $buildExit }
$buildFolder = Resolve-BeamerBuildFolder -Path (Get-BeamerPrintedBuildFolder (Get-Content -LiteralPath $Log)) -Kind app
& .\.venv\Scripts\python.exe ..\tools\import_probe.py win (Join-Path $buildFolder 'dist\Beamer.exe') *>> $Log
$importExit = $LASTEXITCODE
"IMPORT_EXIT $importExit" | Add-Content $Log
if ($importExit -ne 0) { exit $importExit }
'FINISHED' | Add-Content $Log
Write-Output "Build folder: $buildFolder"
