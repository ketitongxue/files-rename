@echo off
rem Build a single-file Windows exe: dist\files-rename.exe
rem Double-click this file to run. The real work is in build_windows.ps1.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build_windows.ps1"
echo.
pause
