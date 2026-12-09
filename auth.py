"""WardWatch access control.

Three ways in, each with its own cookie so one browser can hold all three during a demo:
  staff  (cookie ww_staff) - admin or doctor: username + password, 12-hour session.
  dock   (cookie ww_dock)  - a nurse-station device paired once with a one-time code from the admin.
                             Stays signed in for a year; nurses check in / out of their shift and
                             confirm every action with their personal PIN, so no one has to log out.
  care   (cookie ww_care)  - a patient's caretaker: access code printed on a pass. Sees only that
                             patient, and only while the code is active and the patient is admitted.
Pages tell the server which identity to use with the X-WW-As header (or ?as= on the WebSocket).
"""
import secrets
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request

import db

COOKIES = {"staff": "ww_staff", "dock": "ww_dock", "care": "ww_care"}
TTL = {"staff": 12 * 3600, "dock": 365 * 86400, "care": 30 * 86400}
SHIFT_MAX = 16 * 3600            # a shift left open longer than this is treated as ended
PAIR_TTL = 15 * 60               # dock pairing codes expire after 15 minutes
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L


# ---------------------------------------------------------------- rate limiting
_fails: dict[str, deque] = defaultdict(deque)


def check_rate(key: str, limit: int, window: float):
    """Refuse when `key` has failed `limit` times within `window` seconds."""
    d, now = _fails[key], time.time()
    while d and now - d[0] > window:
        d.popleft()
    if len(d) >= limit:
        wait = int(window - (now - d[0])) + 1
        raise HTTPException(429, f"Too many wrong attempts. Try again in {wait} seconds.")


def fail(key: str):
    _fails[key].append(time.time())


def client_ip(request) -> str:
    return request.client.host if request.client else "?"


# ---------------------------------------------------------------- codes
def new_code() -> str:
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def norm_code(code: str) -> str:
    return "".join(c for c in (code or "").upper() if c.isalnum())


def new_pin(length=4) -> str:
    """Random PIN that no other active user has."""
    for _ in range(200):
        pin = "".join(secrets.choice("0123456789") for _ in range(length))
        if not db.q1("SELECT id FROM users WHERE pin_lookup = ?", db.lookup("pin", pin)):
            return pin
    return new_pin(length + 1)


def valid_pin(pin: str) -> bool:
    return isinstance(pin, str) and pin.isdigit() and 4 <= len(pin) <= 6


# ---------------------------------------------------------------- sessions
def create_session(kind: str, ip: str, user_id=None, dock_id=None, code_id=None) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    db.x("INSERT INTO sessions (token_hash, kind, user_id, dock_id, code_id, created, expires, ip) "
         "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", db.lookup("session", token), kind, user_id, dock_id, code_id,
         now, now + TTL[kind], ip)
    return token


def set_cookie(response, request, kind: str, token: str):
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(COOKIES[kind], token, max_age=TTL[kind], httponly=True, samesite="lax", secure=secure, path="/")


def end_session(token: str | None):
    if token:
        db.x("DELETE FROM sessions WHERE token_hash = ?", db.lookup("session", token))


def staff_label(u: dict) -> str:
    if u["role"] == "nurse":
        return f"Nurse {u['name']}"
    if u["role"] == "doctor":
        return u["name"] if u["name"].lower().startswith("dr") else f"Dr. {u['name']}"
    return f"{u['name']} (admin)"


def principal_from_token(kind: str, token: str | None) -> dict | None:
    """Who is behind this cookie? None if missing, expired or revoked."""
    if kind not in COOKIES or not token:
        return None
    s = db.q1("SELECT * FROM sessions WHERE token_hash = ? AND kind = ?", db.lookup("session", token), kind)
    if not s or s["expires"] < time.time():
        return None
    if kind == "staff":
        u = db.q1("SELECT * FROM users WHERE id = ? AND active = 1 AND role IN ('admin', 'doctor')", s["user_id"])
        if not u:
            return None
        return {"kind": "staff", "role": u["role"], "user_id": u["id"], "name": u["name"],
                "username": u["username"], "label": staff_label(u)}
    if kind == "dock":
        d = db.q1("SELECT * FROM docks WHERE id = ? AND active = 1", s["dock_id"])
        if not d:
            return None
        if not d["last_seen"] or time.time() - d["last_seen"] > 60:
            db.x("UPDATE docks SET last_seen = ? WHERE id = ?", time.time(), d["id"])
        return {"kind": "dock", "role": "dock", "dock_id": d["id"], "name": d["name"], "label": d["name"]}
    c = db.q1("SELECT c.* FROM care_codes c JOIN patients p ON p.id = c.patient_id "
              "WHERE c.id = ? AND c.active = 1 AND p.active = 1", s["code_id"])
    if not c:
        return None
    return {"kind": "care", "role": "caretaker", "code_id": c["id"], "patient_id": c["patient_id"],
            "name": c["caretaker_name"], "relation": c["relation"] or "", "label": f"Caretaker {c['caretaker_name']}"}


def principal(request: Request) -> dict | None:
    kind = request.headers.get("x-ww-as") or request.query_params.get("as") or "staff"
    return principal_from_token(kind, request.cookies.get(COOKIES.get(kind, "")))


def need(*roles):
    """FastAPI dependency: the caller must be signed in with one of `roles`."""
    def dep(request: Request) -> dict:
        p = principal(request)
        if not p:
            raise HTTPException(401, "Please sign in.")
        if p["role"] not in roles:
            raise HTTPException(403, "You do not have access to this.")
        return p
    return dep


# ---------------------------------------------------------------- staff / PIN
def user_by_pin(pin: str) -> dict | None:
    if not valid_pin(pin):
        return None
    return db.q1("SELECT * FROM users WHERE pin_lookup = ? AND active = 1 AND role IN ('nurse', 'doctor')",
                 db.lookup("pin", pin))


def actor_for(p: dict, body: dict, request) -> tuple[str, dict | None]:
    """Name to record for an action. At a dock the nurse confirms with their PIN."""
    if p["kind"] != "dock":
        return p["label"], None
    key = f"pin:dock{p['dock_id']}"
    check_rate(key, 8, 300)
    u = user_by_pin(str(body.get("pin") or ""))
    if not u:
        fail(key)
        db.audit(p["label"], "pin_failed", "")
        raise HTTPException(403, "PIN not recognised.")
    return staff_label(u), u


def on_duty() -> list[dict]:
    return db.q("SELECT s.id AS shift_id, s.started, s.dock_id, u.id AS user_id, u.name FROM shifts s "
                "JOIN users u ON u.id = s.user_id WHERE s.ended IS NULL AND s.started > ? AND u.active = 1 "
                "ORDER BY s.started", time.time() - SHIFT_MAX)


# ---------------------------------------------------------------- first run
def seed(patient_family: dict[str, dict]) -> list[str] | None:
    """Create the first accounts when the database is empty. Returns lines for credentials.txt."""
    if db.q1("SELECT id FROM users LIMIT 1"):
        return None
    import os
    now = time.time()
    admin_pw = os.environ.get("WARDWATCH_ADMIN_PASSWORD") or secrets.token_urlsafe(9)
    doc_pw = secrets.token_urlsafe(9)
    db.x("INSERT INTO users (username, name, role, password_hash, created) VALUES (?, ?, 'admin', ?, ?)",
         "admin", "Administrator", db.hash_password(admin_pw), now)
    doc_pin = new_pin()
    db.x("INSERT INTO users (username, name, role, password_hash, pin_lookup, created) VALUES (?, ?, 'doctor', ?, ?, ?)",
         "drmeera", "Dr. Meera Rao", db.hash_password(doc_pw), db.lookup("pin", doc_pin), now)
    nurses = []
    for name in ("Anjali Nair", "Kavya Hegde"):
        pin = new_pin()
        db.x("INSERT INTO users (name, role, pin_lookup, created) VALUES (?, 'nurse', ?, ?)",
             name, db.lookup("pin", pin), now)
        nurses.append((name, pin))
    pair = f"{secrets.randbelow(10 ** 6):06d}"
    db.x("INSERT INTO docks (name, pair_lookup, pair_expires, created) VALUES (?, ?, ?, ?)",
         "Ward A - Nurse Station", db.lookup("pair", pair), now + 7 * 86400, now)
    lines = [
        "WardWatch - first-run credentials (keep private; delete this file after noting them down)",
        "",
        "ADMIN  (http://127.0.0.1:8000/login)",
        f"  username: admin        password: {admin_pw}",
        "DOCTOR (same login page; PIN also works at the nurse dock)",
        f"  username: drmeera      password: {doc_pw}      PIN: {doc_pin}",
        "",
        "NURSE DOCK (http://127.0.0.1:8000/dock)",
        f"  pairing code for 'Ward A - Nurse Station': {pair}   (valid 7 days, single use)",
        *[f"  Nurse {n}: PIN {p}" for n, p in nurses],
        "",
        "CARETAKER PORTAL (http://127.0.0.1:8000/care)",
    ]
    for pid, fam in patient_family.items():
        code = new_code()
        db.x("INSERT INTO care_codes (patient_id, code_lookup, caretaker_name, relation, created, created_by) "
             "VALUES (?, ?, ?, ?, ?, 'setup')", pid, db.lookup("code", norm_code(code)),
             fam.get("name") or "Family member", fam.get("relation") or "", now)
        lines.append(f"  {pid} {fam.get('patient', '')}: caretaker {fam.get('name')} -> code {code}")
    db.audit("system", "seed", "first-run accounts created")
    return lines
