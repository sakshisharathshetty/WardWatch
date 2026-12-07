#!/usr/bin/env bash
# Start WardWatch (macOS / Linux).
cd "$(dirname "$0")"
VENV="${WARDWATCH_VENV:-$HOME/wardwatch-venv}"
[ -x "$VENV/bin/python" ] || ./setup.sh
echo "Starting WardWatch at http://127.0.0.1:8000  (Ctrl+C to stop)"
( sleep 6; (command -v open >/dev/null && open http://127.0.0.1:8000) || (command -v xdg-open >/dev/null && xdg-open http://127.0.0.1:8000) ) >/dev/null 2>&1 &
exec "$VENV/bin/python" app.py
