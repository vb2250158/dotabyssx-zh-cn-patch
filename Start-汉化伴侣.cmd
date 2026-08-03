@echo off
setlocal
pwsh.exe -NoProfile -ExecutionPolicy Bypass -STA -File "%~dp0scripts\Start-DotAbyssXLocalizationGui.ps1"
endlocal
