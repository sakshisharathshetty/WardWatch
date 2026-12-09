"""WardWatch database: one SQLite file (data/wardwatch.db) on this computer.

Holds staff accounts, login sessions, nurse docks and shifts, patients, caretaker
access codes, alerts, family messages, caretaker requests, AI agent runs, vital
sign history and the audit log. Uses only the Python standard library.
"""
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path

DB_PATH = Path(os.environ.get("WARDWATCH_DB", Path(__file__).parent / "data" / "wardwatch.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, username TEXT UNIQUE, name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('admin', 'doctor', 'nurse')),
  password_hash TEXT, pin_lookup TEXT UNIQUE, active INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('staff', 'dock', 'care')),
  user_id INTEGER, dock_id INTEGER, code_id INTEGER, created REAL NOT NULL, expires REAL NOT NULL, ip TEXT);
CREATE TABLE IF NOT EXISTS docks (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, pair_lookup TEXT UNIQUE, pair_expires REAL,
  paired INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL, last_seen REAL);
CREATE TABLE IF NOT EXISTS shifts (
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, dock_id INTEGER, started REAL NOT NULL, ended REAL);
CREATE TABLE IF NOT EXISTS patients (
  id TEXT PRIMARY KEY, data TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, admitted REAL NOT NULL, discharged REAL);
CREATE TABLE IF NOT EXISTS care_codes (
  id INTEGER PRIMARY KEY, patient_id TEXT NOT NULL, code_lookup TEXT UNIQUE NOT NULL, caretaker_name TEXT NOT NULL,
  relation TEXT, phone TEXT, active INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL, created_by TEXT,
  presence TEXT NOT NULL DEFAULT 'unknown', presence_time REAL);
CREATE TABLE IF NOT EXISTS alerts (id INTEGER PRIMARY KEY, patient_id TEXT NOT NULL, resolved INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, patient_id TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS requests (id INTEGER PRIMARY KEY, patient_id TEXT NOT NULL, code_id INTEGER, open INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, patient_id TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS vitals (patient_id TEXT NOT NULL, t REAL NOT NULL, hr REAL, spo2 REAL, sbp REAL, rr REAL, temp REAL);
CREATE INDEX IF NOT EXISTS vitals_pt ON vitals (patient_id, t);
CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY, t REAL NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT);
"""

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None
_secret: bytes = b""


def init(path: Path = DB_PATH):
    """Open (or create) the database file and make sure every table exists."""
    global _conn, _secret
    path.parent.mkdir(parents=True, exist_ok=True)
    _conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    _conn.row_factory = sqlite3.Row
    _conn.execute("PRAGMA journal_mode=WAL")
    _conn.execute("PRAGMA foreign_keys=ON")
    _conn.executescript(SCHEMA)
    s = get_meta("secret")
    if not s:
        s = secrets.token_hex(32)
        set_meta("secret", s)
    _secret = bytes.fromhex(s)


# ---------------------------------------------------------------- basic queries
def x(sql: str, *params) -> int:
    """Run a write; returns the new row id."""
    with _lock:
        return _conn.execute(sql, params).lastrowid


def many(sql: str, rows: list):
    with _lock:
        _conn.execute("BEGIN")
        try:
            _conn.executemany(sql, rows)
            _conn.execute("COMMIT")
        except Exception:
            _conn.execute("ROLLBACK")
            raise


def q(sql: str, *params) -> list[dict]:
    with _lock:
        return [dict(r) for r in _conn.execute(sql, params).fetchall()]


def q1(sql: str, *params) -> dict | None:
    rows = q(sql, *params)
    return rows[0] if rows else None


def get_meta(key: str, default=None):
    with _lock:
        r = _conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return r["value"] if r else default


def set_meta(key: str, value: str):
    x("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", key, value)


# ---------------------------------------------------------------- hashing
def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 200_000).hex()
    return f"pbkdf2$200000${salt}${h}"


def verify_password(pw: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        _, it, salt, h = stored.split("$")
        got = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), int(it)).hex()
        return hmac.compare_digest(got, h)
    except Exception:
        return False


def lookup(kind: str, value: str) -> str:
    """Keyed hash used to find a PIN / code / token without storing it in plain text."""
    return hmac.new(_secret, f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()


# ---------------------------------------------------------------- JSON-row tables
def save_json(table: str, row_id: int, patient_id: str, data: dict, **cols):
    names = ["id", "patient_id", "data", *cols.keys()]
    vals = [row_id, patient_id, json.dumps(data), *cols.values()]
    upd = ", ".join(f"{n} = excluded.{n}" for n in names[1:])
    x(f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))}) "
      f"ON CONFLICT(id) DO UPDATE SET {upd}", *vals)


def load_json(table: str, where: str = "1", *params, order="id DESC", limit: int = 500) -> list[dict]:
    return [json.loads(r["data"]) for r in q(f"SELECT data FROM {table} WHERE {where} ORDER BY {order} LIMIT ?",
                                             *params, limit)]


def max_id(table: str) -> int:
    r = q1(f"SELECT MAX(id) AS m FROM {table}")
    return int(r["m"] or 0)


# ---------------------------------------------------------------- vitals
def add_vitals(rows: list[tuple]):
    many("INSERT INTO vitals (patient_id, t, hr, spo2, sbp, rr, temp) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)


def recent_vitals(pid: str, n: int) -> list[dict]:
    rows = q("SELECT t, hr, spo2, sbp, rr, temp FROM vitals WHERE patient_id = ? ORDER BY t DESC LIMIT ?", pid, n)
    out = []
    for r in reversed(rows):
        r = {k: (int(v) if k in ("hr", "spo2", "sbp", "rr") else v) for k, v in r.items()}
        out.append(r)
    return out


def prune(keep_hours: float = 24, keep_runs: int = 1000):
    x("DELETE FROM vitals WHERE t < ?", time.time() - keep_hours * 3600)
    x("DELETE FROM runs WHERE id <= (SELECT MAX(id) FROM runs) - ?", keep_runs)
    x("DELETE FROM sessions WHERE expires < ?", time.time())


# ---------------------------------------------------------------- audit
def audit(actor: str, action: str, detail: str = ""):
    x("INSERT INTO audit (t, actor, action, detail) VALUES (?, ?, ?, ?)", time.time(), actor, action, detail)
