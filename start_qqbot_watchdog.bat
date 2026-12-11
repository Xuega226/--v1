@echo off
rem ---------------------------------------------------------------------------
rem  start_qqbot_watchdog.bat - start the QQBot watchdog in the background.
rem
rem  Notes that cost real debugging time:
rem    * "powershell ... -WindowStyle Hidden" used to run WITHOUT "start", so this
rem      window waited on the hidden process and the watchdog was its child: closing
rem      or killing this window took the watchdog with it. "start" detaches it.
rem    * the watchdog used to default to the legacy NapCat.Shell launcher (registry
rem      QQ), which on this machine cannot inject at all. The bootmain profile is the
rem      one that actually produces a listener on 3001.
rem    * PowerShell 7 is preferred when installed (UTF-8 by default). The exe is
rem      chosen directly here instead of going through _ps_launcher.cmd, because the
rem      watchdog has to be started with "start" so it survives this window closing.
rem ---------------------------------------------------------------------------
setlocal
chcp 65001 >nul 2>&1
cd /d "%~dp0"
title Unnameko - start QQBot watchdog

rem ROOT without a trailing "\." : a bare dot inside a quoted argument confused cmd
rem ("\. was unexpected at this time") and shut the whole script down.
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "BOMFIX=%~dp0tools\Ensure-Utf8Bom.ps1"

if exist "%BOMFIX%" call "%~dp0_ps_launcher.cmd" "%BOMFIX%" -Root "%ROOT%" -Quiet

set "PS_EXE=powershell"
where pwsh.exe >nul 2>&1
if not errorlevel 1 set "PS_EXE=pwsh"

echo Starting QQBot watchdog in the background (auto-restart NapCat + qq_bot.py) with %PS_EXE% ...
rem start "" returns immediately and -WindowStyle Hidden keeps it invisible, so the
rem watchdog is NOT a child of this window: closing this window no longer kills it.
start "" %PS_EXE% -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0qqbot_watchdog.ps1" -Root "%ROOT%" %*

echo.
echo Watchdog is starting in the background.
echo   status : powershell -ExecutionPolicy Bypass -File qqbot_control.ps1 -Action status
echo   check  : powershell -ExecutionPolicy Bypass -File qqbot_control.ps1 -Action check
echo   stop   : powershell -ExecutionPolicy Bypass -File qqbot_control.ps1 -Action stop -IncludeNapcat
echo   log    : tools\logs\qqbot_watchdog.log
echo.
echo Tip: for the full panel (start/stop/status in one place) use start_console.bat.
timeout /t 8 >nul 2>&1
endlocal
