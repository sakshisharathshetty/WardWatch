#!/usr/bin/env bash
# WardWatch one-time setup for macOS / Linux: venv, libraries, IBM Granite model.
set -e
cd "$(dirname "$0")"
echo "=== WardWatch setup ==="

PY=python3
command -v $PY >/dev/null 2>&1 || PY=python
command -v $PY >/dev/null 2>&1 || { echo "[X] Python 3.10+ not found. Install it from https://www.python.org/downloads/"; exit 1; }

# On a Mac, a venv inside iCloud-synced folders (Desktop/Documents) can break; keep it in the home folder.
VENV="${WARDWATCH_VENV:-$HOME/wardwatch-venv}"
if [ ! -x "$VENV/bin/python" ]; then
  echo "[1/3] Creating virtual environment at $VENV ..."
  $PY -m venv "$VENV"
else
  echo "[1/3] Virtual environment already exists at $VENV"
fi

echo "[2/3] Installing Python libraries ..."
"$VENV/bin/python" -m pip install --upgrade pip >/dev/null
"$VENV/bin/python" -m pip install -r requirements.txt

if command -v ollama >/dev/null 2>&1; then
  echo "[3/3] Downloading IBM Granite model granite4.1:3b (about 2 GB, one time) ..."
  ollama pull granite4.1:3b
else
  echo "[3/3] [!] Ollama not found. Install it from https://ollama.com/download, open it once,"
  echo "          then run: ollama pull granite4.1:3b  (WardWatch still runs with backup rules)."
fi
echo
echo "Setup finished. Start WardWatch with ./run.sh"
