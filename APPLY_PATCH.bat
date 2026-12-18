@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 "%~dp0patch_manager.py" %*
  goto :eof
)
where python >nul 2>nul
if %errorlevel%==0 (
  python "%~dp0patch_manager.py" %*
  goto :eof
)
echo Python 3 is not installed or not available in PATH.
echo Install Python 3 from https://www.python.org/downloads/windows/
echo During installation, enable "Add python.exe to PATH".
pause
