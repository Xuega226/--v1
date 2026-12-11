@echo off
rem ---------------------------------------------------------------------------
rem  show_qqbot_status.bat - double-click for one live snapshot (= -Live).
rem  Uses _ps_launcher.cmd, which prefers PowerShell 7 and falls back to 5.1.
rem ---------------------------------------------------------------------------
setlocal
chcp 65001 >nul 2>&1
cd /d "%~dp0"
title Unnameko - live status

rem ROOT without a trailing "\." : a bare dot inside a quoted argument confused
rem cmd ("\. was unexpected at this time") and shut the whole script down.
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

call "%~dp0_ps_launcher.cmd" "%~dp0unnameko_console.ps1" -Root "%ROOT%" -Live
if errorlevel 1 (
  echo.
  echo Could not read the live panel. Try the read-only view:
  echo   powershell -ExecutionPolicy Bypass -File "%~dp0unnameko_console.ps1" -Status
  echo.
  pause
)

endlocal
