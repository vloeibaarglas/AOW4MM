@echo off
setlocal
cd /d "%~dp0"
if errorlevel 1 goto failed
if exist ".venv\Scripts\python.exe" goto have_venv
echo Creating the private .venv...
python -m venv .venv
if errorlevel 1 goto failed
:have_venv
".venv\Scripts\python.exe" "%~dp0tools\venv_check.py" "%~dp0requirements.txt"
if errorlevel 2 goto failed
if not errorlevel 1 goto launch
echo Installing the pinned PySide6 into .venv...
".venv\Scripts\python.exe" -m pip --version >nul 2>&1
if not errorlevel 1 goto install
".venv\Scripts\python.exe" -m ensurepip --upgrade
if errorlevel 1 goto failed
:install
".venv\Scripts\python.exe" -m pip install --only-binary=:all: -r "%~dp0requirements.txt"
if errorlevel 1 goto failed
".venv\Scripts\python.exe" "%~dp0tools\venv_check.py" "%~dp0requirements.txt"
if errorlevel 1 goto failed
:launch
if not exist ".venv\Scripts\pythonw.exe" goto failed
start "" ".venv\Scripts\pythonw.exe" "%~dp0app.py" %*
exit /b 0
:failed
echo Could not set up the desktop application. See the messages above.
echo If this keeps happening, delete the .venv folder next to this file and try again.
pause
exit /b 1
