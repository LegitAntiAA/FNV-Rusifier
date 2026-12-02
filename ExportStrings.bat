@echo off
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONUTF8=1
where py >nul 2>nul
if errorlevel 1 (
  python "export_strings.py" %*
) else (
  py -3 "export_strings.py" %*
)
set RC=%ERRORLEVEL%
pause
exit /b %RC%
