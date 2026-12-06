@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-windows.ps1"
set "AMH_EXIT=%ERRORLEVEL%"
if not "%AMH_EXIT%"=="0" echo Setup did not finish. Review the messages above.
pause
exit /b %AMH_EXIT%
