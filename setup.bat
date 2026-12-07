@echo off
REM WardWatch one-time setup for Windows: venv, libraries, IBM Granite model.
cd /d "%~dp0"
echo.
echo === WardWatch setup ===
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [X] Python was not found. Install Python 3.10+ from https://www.python.org/downloads/
  echo     and tick "Add python.exe to PATH" during install. Then run setup.bat again.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/3] Creating virtual environment .venv ...
  python -m venv .venv || goto :fail
) else (
  echo [1/3] Virtual environment already exists.
)

echo [2/3] Installing Python libraries (a few minutes the first time) ...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :fail

where ollama >nul 2>nul
if errorlevel 1 (
  echo [3/3] [!] Ollama was not found. Install it from https://ollama.com/download ,
  echo           open the Ollama app once, then run:  ollama pull granite4.1:3b
  echo           WardWatch still runs without it, using the backup rules.
) else (
  echo [3/3] Downloading IBM Granite model granite4.1:3b (about 2 GB, one time) ...
  ollama pull granite4.1:3b
)

echo.
echo Setup finished. Start WardWatch with run.bat
pause
exit /b 0

:fail
echo.
echo [X] Setup failed. See the messages above.
pause
exit /b 1
