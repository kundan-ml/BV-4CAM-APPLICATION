@echo off
setlocal
set "BV_MODELS=%~dp0Runtime"
if not "%~1"=="" goto selected
echo Drag the selected BV 4CAM data folder onto this file, or pass its full path.
pause
exit /b 1
:selected
"%BV_MODELS%\python\3.12\python.exe" -I "%BV_MODELS%\install_runtime.py" --data "%~1"
exit /b %ERRORLEVEL%
