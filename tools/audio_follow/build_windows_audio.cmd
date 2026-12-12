@echo off
setlocal
if "%~1"=="" exit /b 2
call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat" >nul
if errorlevel 1 exit /b %errorlevel%
cl /nologo /std:c++17 /EHsc /O2 "%~dp0windows_audio.cpp" /Fe:"%~1" /Fo:"%~dp1windows_audio.obj" ole32.lib mmdevapi.lib winmm.lib avrt.lib
exit /b %errorlevel%
