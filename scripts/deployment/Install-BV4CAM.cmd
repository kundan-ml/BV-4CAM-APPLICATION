@echo off
setlocal
set "BV4CAM_OFFLINE_SETUP=1"
for %%F in ("%~dp0*-setup.exe") do (
    if exist "%%~fF" (
        start "" /wait "%%~fF"
        exit /b
    )
)
echo BV 4CAM installer was not found. Extract the complete download first.
pause
exit /b 1
