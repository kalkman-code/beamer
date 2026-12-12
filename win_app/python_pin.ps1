# The one CPython the Windows build uses, read by build_win_app.ps1 and build_portable.ps1.
# 3.14.5 is what shipped: public 1.5.19 and 1.6.0-beta.30 (build 8255) both bundle python314.dll
# 3.14.5. PyPI has cp314 WinRT wheels, so nothing is compiled on the build machine; 3.15 has no
# such wheels, which is why an interpreter that is not this one needed a private wheelhouse.
$BeamerPythonPin = '3.14.5'
$BeamerPythonTag = 'cp' + (($BeamerPythonPin -split '\.')[0..1] -join '')

function Assert-BeamerPython {
    param([Parameter(Mandatory = $true)][string]$Python, [Parameter(Mandatory = $true)][string]$What)
    $ErrorActionPreference = 'Continue'
    $Probe = "import platform, struct; print(platform.python_version()); print(struct.calcsize('P') * 8)"
    $Output = @(& $Python -c $Probe 2>&1)
    if ($LASTEXITCODE -ne 0 -or $Output.Count -lt 2) {
        throw "Could not run $What ($Python) to read its version: $($Output -join ' ')"
    }
    $Found = "$($Output[0])".Trim()
    $Bits = "$($Output[1])".Trim()
    if ($Found -ne $BeamerPythonPin -or $Bits -ne '64') {
        throw ("The Windows build is pinned to 64-bit CPython $BeamerPythonPin, but $What ($Python) is CPython $Found ($Bits-bit). " +
            "Install CPython $BeamerPythonPin and put it first on PATH; if win_app\.venv was made with another version, delete win_app\.venv and run again.")
    }
    Write-Output "PYTHON_PIN_OK $What is CPython $Found 64-bit ($Python)"
}

# Checks the interpreter a build would use: the existing virtual environment, otherwise the python
# on PATH that would create it. Runs before anything is installed or built.
function Assert-BeamerBuildPython {
    param([Parameter(Mandatory = $true)][string]$VenvPython)
    if (Test-Path -LiteralPath $VenvPython) {
        Assert-BeamerPython $VenvPython 'the build virtual environment'
        return
    }
    $PathPython = Get-Command python -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source
    if (-not $PathPython) { throw 'Python was not found on PATH' }
    Assert-BeamerPython $PathPython 'the python on PATH'
}
