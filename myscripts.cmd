@echo off

cd /d "%~dp0"

call install\install_autohotkey.cmd

echo Find python executable...
python --version >nul 2>&1
if not %errorlevel%==0 (
    call install\install_python.cmd
    if errorlevel 1 exit /b 1
)

title myscriptsmgr

"%~dp0.venv\Scripts\python.exe" --version >nul 2>&1
if errorlevel 1 (
  echo Create or repair myscripts virtual environment...
  python -m venv "%~dp0.venv" --system-site-packages
  if errorlevel 1 exit /b 1
)
call "%~dp0.venv\Scripts\activate.bat"
if errorlevel 1 exit /b 1

echo Install packages...
python -m pip --disable-pip-version-check install -r requirements.txt >nul
if errorlevel 1 exit /b 1

python myscripts.py %*
