param(
    [Parameter(Mandatory=$true)][string]$Source,
    [Parameter(Mandatory=$true)][string]$Sha,
    [Parameter(Mandatory=$true)][string]$Log
)
$ErrorActionPreference = 'Stop'
if ((git -C $Source rev-parse HEAD) -ne $Sha) { throw 'Candidate SHA mismatch' }
Set-Location (Join-Path $Source 'win_app')
& pwsh -NoProfile -File .\build_win_app.ps1 -Release *> $Log
$buildExit = $LASTEXITCODE
"BUILD_EXIT $buildExit" | Add-Content $Log
if ($buildExit -ne 0) { exit $buildExit }
& .\.venv\Scripts\python.exe ..\tools\import_probe.py win .\dist\Beamer.exe *>> $Log
$importExit = $LASTEXITCODE
"IMPORT_EXIT $importExit" | Add-Content $Log
if ($importExit -ne 0) { exit $importExit }
'FINISHED' | Add-Content $Log
