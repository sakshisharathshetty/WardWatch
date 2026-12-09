# WardWatch – notes for Claude

- Start with `docs/CODE_GRAPH.md` (modules, functions with line numbers, routes with allowed roles, which page calls
  what). Open only the lines you need. After changing code, run `python tools/code_graph.py` to refresh it.
- Python venv: `~/wardwatch-venv` (macOS). Run: `~/wardwatch-venv/bin/python app.py`.
- Test on a throwaway DB and port, never on `data/wardwatch.db`:
  `WARDWATCH_DB=/tmp/ww-test.db WARDWATCH_PORT=8011 python app.py`, then
  `python tests/smoke_test.py http://127.0.0.1:8011 /tmp/ww-test.db.credentials.txt` (first-run credentials are
  written next to a non-default DB; only the default DB writes `data/credentials.txt`).
- Every API route must declare roles with `Depends(need(...))`. Caretakers must only receive data via `send_care()` /
  `care_view()`; `broadcast()` goes to staff and docks only. Dock write actions take a PIN via `auth.actor_for()`.
- In-memory lists (`alerts`, `requests_`, `family_updates`) are write-through to SQLite: call `save_alert`,
  `save_request`, `db.save_json` after every change.
- No new dependencies without need: the database and auth use only the standard library.
