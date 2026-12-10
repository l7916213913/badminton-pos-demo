@echo off
chcp 65001 >nul
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\start-pos.ps1" %*
if errorlevel 1 (echo. & pause) else (timeout /t 4 >nul)
