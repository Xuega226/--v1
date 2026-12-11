@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\start_deepseek_harness.ps1" %*
if errorlevel 1 pause
