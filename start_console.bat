@echo off
rem ---------------------------------------------------------------------------
rem  start_console.bat - double-clickable entry for the Unnameko console.
rem
rem  What it does, and why:
rem    * _ps_launcher.cmd prefers PowerShell 7 (pwsh.exe) when installed and falls
rem      back to Windows PowerShell 5.1. On 7 UTF-8 is the default, which is where
rem      the BOM trouble below comes from in the first place.
rem    * chcp 65001 is not enough on its own: cmd.exe keeps its own output encoding,
rem      so PYTHONIOENCODING plus the console fixing its own code page covers both
rem      directions of Chinese text.
rem    * 5.1 reads a BOM-less .ps1 as ANSI, turning every Chinese label into garbage
rem      (or a parse error). tools\Ensure-Utf8Bom.ps1 restores the markers first;
rem      under 7 it is a harmless no-op.
rem
rem  Keys: s/S/r QQBot, f live status, v login QR, p/P/R pet, t/T TTS, a all,
rem        l logs, c clear, h help, q quit.
rem ---------------------------------------------------------------------------
setlocal
chcp 65001 >nul 2>&1
cd /d "%~dp0"
title Unnameko Console
set "PYTHONIOENCODING=utf-8"

rem ROOT without a trailing "\." : a bare dot inside a quoted argument confused cmd
rem ("\. was unexpected at this time") and shut the whole script down.
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "CONSOLE=%~dp0unnameko_console.ps1"
set "BOMFIX=%~dp0tools\Ensure-Utf8Bom.ps1"
set "LAUNCHER=%~dp0_ps_launcher.cmd"

if not exist "%CONSOLE%" (
  echo [ERROR] unnameko_console.ps1 not found next to this file.
  echo         Expected: %CONSOLE%
  echo.
  pause
  exit /b 2
)

rem Restore the UTF-8 BOM markers first; a no-op when everything is already fine.
if exist "%BOMFIX%" call "%LAUNCHER%" "%BOMFIX%" -Root "%ROOT%" -Quiet

call "%LAUNCHER%" "%CONSOLE%" -Root "%ROOT%" %*
set "EXITCODE=%ERRORLEVEL%"

if not "%EXITCODE%"=="0" (
  echo.
  echo Console exited with code %EXITCODE%.
  echo A read-only panel usually still works:
  echo   powershell -ExecutionPolicy Bypass -File "%~dp0unnameko_console.ps1" -Status
  echo   powershell -ExecutionPolicy Bypass -File "%~dp0tools\Ensure-Utf8Bom.ps1" -Root "%~dp0"
  echo.
  pause
)

endlocal
