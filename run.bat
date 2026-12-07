@echo off
REM Start WardWatch and open it in the browser.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo WardWatch is not set up yet. Running setup.bat first...
  call setup.bat
)
echo Starting WardWatch at http://127.0.0.1:8000  (close this window to stop)
start "" /b cmd /c "timeout /t 6 >nul & start http://127.0.0.1:8000"
".venv\Scripts\python.exe" app.py
pause
