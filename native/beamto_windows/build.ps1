param([Parameter(Mandatory = $true)][string]$OutputDir, [switch]$Tests)
$ErrorActionPreference = 'Stop'
$OutputDir = [IO.Path]::GetFullPath($OutputDir)
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$Compiler = Get-Command cl.exe -ErrorAction SilentlyContinue
if (-not $Compiler) {
    $VsWhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    if (-not (Test-Path $VsWhere)) { throw 'Beam to needs Visual Studio C++ Build Tools and the Windows SDK.' }
    $Vs = & $VsWhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if (-not $Vs) { throw 'Beam to needs Visual Studio C++ Build Tools and the Windows SDK.' }
    $DevCmd = Join-Path $Vs 'Common7\Tools\VsDevCmd.bat'
    # Import only the build environment; no user profile or command text is evaluated.
    $Environment = & $env:ComSpec /d /s /c "call `"$DevCmd`" -arch=x64 -host_arch=x64 >nul && set"
    if ($LASTEXITCODE -ne 0) { throw 'Could not initialise the Visual Studio x64 environment.' }
    foreach ($Line in $Environment) {
        if ($Line -match '^([^=]+)=(.*)$') { [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2], 'Process') }
    }
}
# The repo-root VERSION decides, as it does for the settings window's Alpha marks (core/alpha.py).
$AlphaFlag = if ((Get-Content (Join-Path $PSScriptRoot '..\..\VERSION') -Raw).Trim() -match '-alpha\.') { '/DBEAMER_ALPHA' } else { '/DBEAMER_RELEASE' }
Push-Location $OutputDir
try {
    $Definition = Join-Path $PSScriptRoot 'beamto.def'
    & cl.exe /nologo /std:c++17 /EHsc /W4 /WX /O2 /MT /LD /DUNICODE /D_UNICODE /D_WIN32_WINNT=0x0A00 $AlphaFlag `
        (Join-Path $PSScriptRoot 'beamto.cpp') /link /OUT:BeamerShell.dll "/DEF:$Definition" windowsapp.lib runtimeobject.lib shell32.lib user32.lib ole32.lib advapi32.lib uuid.lib
    if ($LASTEXITCODE -ne 0) { throw 'Beam to shell extension compilation failed.' }
    if ($Tests) {
        & cl.exe /nologo /std:c++17 /EHsc /W4 /WX /O2 /MT /DUNICODE /D_UNICODE /D_WIN32_WINNT=0x0A00 $AlphaFlag `
            (Join-Path $PSScriptRoot 'tests.cpp') /link /OUT:BeamerShellTests.exe windowsapp.lib runtimeobject.lib shell32.lib user32.lib ole32.lib advapi32.lib uuid.lib
        if ($LASTEXITCODE -ne 0) { throw 'Beam to native tests compilation failed.' }
        & .\BeamerShellTests.exe
        if ($LASTEXITCODE -ne 0) { throw 'Beam to native tests failed.' }
    }
} finally {
    Pop-Location
}
