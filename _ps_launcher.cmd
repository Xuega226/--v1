@echo off
rem ============================================================================
rem  _ps_launcher.cmd - shared PowerShell launcher for the Unnameko entry points.
rem
rem  Called as:  call "%~dp0_ps_launcher.cmd" "<script.ps1>" [extra args...]
rem
rem  Prefers PowerShell 7+ (pwsh.exe) when installed, falls back to Windows PowerShell
rem  5.1 (powershell.exe). PowerShell 7 is a side-by-side install - it never replaces
rem  5.1 - so "use 7" can only mean "use 7 when it exists".
rem
rem  Why prefer 7: UTF-8 is the default there, which removes the whole class of
rem  "BOM-less .ps1 read as ANSI -> Chinese becomes mojibake / a parse error" problems
rem  that tools\Ensure-Utf8Bom.ps1 only papers over on 5.1.
rem
rem  Sets %PS_ENGINE% for the caller ("PowerShell 7" / "Windows PowerShell 5.1") and
rem  returns the script's exit code.
rem ============================================================================
setlocal
set "PS_SCRIPT=%~1"
shift
set "PS_ARGSTR="
:collect_args
if "%~1"=="" goto :done_args
set "PS_ARGSTR=%PS_ARGSTR% %1"
shift
goto :collect_args
:done_args

set "PS_ENGINE=Windows PowerShell 5.1"
where pwsh.exe >nul 2>&1
if errorlevel 1 goto :use_51

rem Select the engine once; preserve the task's exit code without replaying it.
pwsh.exe -NoProfile -ExecutionPolicy Bypass -File "%PS_SCRIPT%" %PS_ARGSTR%
set "PS_EXIT=%ERRORLEVEL%"
endlocal & set "PS_ENGINE=PowerShell 7" & exit /b %PS_EXIT%

:use_51
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%PS_SCRIPT%" %PS_ARGSTR%
set "PS_EXIT=%ERRORLEVEL%"
endlocal & set "PS_ENGINE=Windows PowerShell 5.1" & exit /b %PS_EXIT%
