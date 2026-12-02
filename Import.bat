@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0"
if errorlevel 1 goto folder_error
if not exist "%~dp0fnv_rusifier.py" goto missing_tool
where py >nul 2>nul
if errorlevel 1 goto try_python
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 goto try_python
set "FNV_PY=py"
set "FNV_PY_ARGS=-3"
goto run
:try_python
where python >nul 2>nul
if errorlevel 1 goto missing_python
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 goto missing_python
set "FNV_PY=python"
set "FNV_PY_ARGS="
:run
"%FNV_PY%" %FNV_PY_ARGS% "%~dp0fnv_rusifier.py" import --apply %*
set "FNV_EXIT=%errorlevel%"
echo.
if not "%FNV_EXIT%"=="0" echo Import failed. Read the error above. Exit code: %FNV_EXIT%
pause
exit /b %FNV_EXIT%
:missing_python
echo Python 3.10 or newer was not found. Install Python and enable its launcher or PATH option.
pause
exit /b 2
:missing_tool
echo fnv_rusifier.py was not found. Extract the complete archive before running Import.bat.
pause
exit /b 2
:folder_error
echo Cannot open the tool folder. Extract the archive to a local folder and try again.
pause
exit /b 2
