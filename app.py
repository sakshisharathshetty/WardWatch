"""WardWatch server: monitoring loop, AI agent runs, alerts, escalation, access control, API and WebSocket.

Run:  python app.py    then open http://127.0.0.1:8000
"""
import asyncio
import copy
import json
import os
import re
import secrets
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

import auth
import db
from agent import DEFAULT_SCREEN, WardAgent, find_abnormal, find_concerns, model_status, news2, safety_rules
from auth import need
from knowledge import KnowledgeBase
from simulator import MODES, Monitor, mode_label

ROOT = Path(__file__).parent
STATIC = ROOT / "static"
DATA = ROOT / "data"
HISTORY_LEN = 120
MAX_RUNS = 100
KEEP_IN_MEMORY = 300

STAFF = ("admin", "doctor")          # signed-in staff (laptop / phone)
VIEW = ("admin", "doctor", "dock")   # anyone who sees the whole ward

REQUEST_KINDS = {
    "visit": "Can I come in to see the patient?",
    "update": "Please give me an update",
    "items": "I have brought medicines / items",
    "concern": "I noticed something worrying",
    "other": "Other",
}

# ---------------------------------------------------------------- state (in memory, saved to SQLite)
settings = {
    "running": True,
    "tick": 2.0,             # seconds between readings
    "agent_cooldown": 15.0,  # min seconds between agent runs for the same patient
    "escalate_after": 60.0,  # seconds before an unacknowledged MEDIUM alert goes to the doctor
    "model": "granite4.1:3b",
    "screen": copy.deepcopy(DEFAULT_SCREEN),
}

patients: dict[str, dict] = {}
monitors: dict[str, Monitor] = {}
history: dict[str, deque] = {}
status: dict[str, dict] = {}
alerts: list[dict] = []
family_updates: list[dict] = []
requests_: list[dict] = []
runs: deque = deque(maxlen=MAX_RUNS)
last_check: dict[str, float] = {}
in_flight: set[str] = set()
model_info: dict = {"ollama": False, "model": settings["model"], "available": False, "installed": []}
counters = {"alert": 0, "run": 0, "family": 0, "request": 0, "decisions": 0}
care_last: dict[str, str] = {}

kb: KnowledgeBase | None = None
agent: WardAgent | None = None
clients: dict[WebSocket, dict] = {}


def get_settings():
    return copy.deepcopy(settings)


def save_settings():
    db.set_meta("settings", json.dumps(settings))


def save_alert(a):
    db.save_json("alerts", a["id"], a["patient_id"], a, resolved=int(a["resolved"]))


def save_request(r):
    db.save_json("requests", r["id"], r["patient_id"], r, code_id=r.get("code_id"), open=int(r["open"]))


def trim(lst: list, keep_if=lambda x: False):
    """Keep memory bounded; everything stays in the database."""
    while len(lst) > KEEP_IN_MEMORY:
        for i in range(len(lst) - 1, -1, -1):
            if not keep_if(lst[i]):
                del lst[i]
                break
        else:
            break


def add_patient_internal(p: dict):
    patients[p["id"]] = p
    monitors[p["id"]] = Monitor(p)
    history[p["id"]] = deque(db.recent_vitals(p["id"], HISTORY_LEN), maxlen=HISTORY_LEN)
    status[p["id"]] = {"state": "Stable", "note": "Monitoring started.", "news2": 0, "mode": "stable",
                       "mode_label": "Normal"}
    if kb:
        kb.add_patient(p)


def open_alert(pid: str):
    for a in alerts:
        if a["patient_id"] == pid and not a["resolved"]:
            return a
    return None


def caretakers(pid: str | None = None) -> list[dict]:
    sql = ("SELECT id, patient_id, caretaker_name AS name, relation, phone, presence, presence_time, created, created_by "
           "FROM care_codes WHERE active = 1")
    return db.q(sql + " AND patient_id = ? ORDER BY id", pid) if pid else db.q(sql + " ORDER BY id")


# ---------------------------------------------------------------- websocket
async def _send_all(targets, kind, data):
    msg = json.dumps({"type": kind, "data": data})
    for ws in targets:
        try:
            await ws.send_text(msg)
        except Exception:
            clients.pop(ws, None)


async def broadcast(kind: str, data):
    """Send to staff and nurse docks (never to caretakers)."""
    await _send_all([ws for ws, p in list(clients.items()) if p["kind"] in ("staff", "dock")], kind, data)


async def send_care(pid: str, kind: str, data):
    """Send to the caretakers of one patient only."""
    await _send_all([ws for ws, p in list(clients.items()) if p["kind"] == "care" and p["patient_id"] == pid],
                    kind, data)


async def close_where(pred, code=4401):
    for ws, p in list(clients.items()):
        if pred(p):
            clients.pop(ws, None)
            try:
                await ws.close(code=code)
            except Exception:
                pass


# ---------------------------------------------------------------- caretaker view
def care_view(pid: str) -> dict:
    """What the caretaker outside sees: plain language, no clinical numbers."""
    p = patients[pid]
    first = p["name"].split()[0]
    a = open_alert(pid)
    if not a:
        level, head = "stable", f"{first} is stable"
        detail = ("WardWatch is watching the vital signs continuously. If anything changes, this page will "
                  "sound an alert and the nurse will be told at the same time.")
    elif a["acknowledged"]:
        level, head = "attending", f"{a.get('ack_by') or 'The care team'} is with {first}"
        detail = "The care team is attending now. Please wait near the ward entrance; staff will update you here."
    elif a["urgency"] == "high" or a["escalated"]:
        level, head = "doctor", f"{first} needs attention: nurse and doctor alerted"
        detail = ("The doctor and nurse have been alerted and are on the way. Please stay near the ward entrance "
                  "in case staff need you.")
    else:
        level, head = "nurse", f"{first} needs attention: nurse alerted"
        detail = "The nurse has been alerted and will check now. Please stay near the ward entrance."
    return {"patient_id": pid, "name": p["name"], "bed": p["bed"], "level": level, "headline": head,
            "detail": detail, "alert_id": a["id"] if a else None, "since": a["updated"] if a else None,
            "t": time.time()}


async def push_care(pid: str):
    if pid not in patients:
        return
    v = care_view(pid)
    sig = f"{v['level']}|{v['alert_id']}|{v['headline']}"
    if care_last.get(pid) == sig:
        return
    care_last[pid] = sig
    await send_care(pid, "care_status", v)


# ---------------------------------------------------------------- family messages
def pronouns(p):
    g = (p.get("gender") or "").upper()
    return ("her", "she") if g.startswith("F") else ("him", "he") if g.startswith("M") else ("them", "they")


def draft_family_message(p: dict, a: dict) -> str:
    first = p["name"].split()[0]
    obj, subj = pronouns(p)
    fam = p.get("family", {}).get("name", "family member")
    at = time.strftime("%H:%M", time.localtime(a["created"]))
    if a["urgency"] == "high":
        who = f"the doctor is with {obj} now"
    elif a.get("escalated"):
        who = f"the nurse and doctor are checking on {obj}"
    else:
        who = f"the nurse is checking on {obj}"
    return (f"Hello {fam}, this is the ward team. {first} had a change in condition at {at} and {who}. "
            f"{subj.capitalize()} is being closely watched and we will update you soon. "
            f"Please wait near the ward entrance or use 'Call the nurse' on this page if you need us.")


# ---------------------------------------------------------------- agent handling
async def run_agent(pid: str, vitals: dict, manual=False):
    if pid in in_flight or pid not in patients:
        return None
    in_flight.add(pid)
    last_check[pid] = time.time()
    p = patients[pid]
    try:
        state = await asyncio.to_thread(agent.run, p, vitals)
    except Exception as e:
        print("agent error:", e)
        return None
    finally:
        in_flight.discard(pid)
    if pid not in patients:  # discharged while the AI was thinking
        return None

    counters["run"] += 1
    decision = state.get("decision")
    run = {
        "id": counters["run"], "t": time.time(), "patient_id": pid, "patient_name": p["name"], "bed": p["bed"],
        "vitals": vitals, "findings": state.get("findings", []), "context": state.get("context", []),
        "decision": decision, "prompt": state.get("prompt", ""), "raw": state.get("raw", ""),
        "trace": state.get("trace", []), "manual": manual, "alert_id": None,
    }
    if decision:
        counters["decisions"] += 1
        status[pid]["note"] = f"{decision['urgency'].upper()}: {decision['reason']}"
        if decision["urgency"] in ("medium", "high"):
            run["alert_id"] = await raise_alert(p, run)
        else:
            status[pid]["note"] = f"Keep watching: {decision['reason']}"
    else:
        status[pid]["note"] = "All vitals normal for this patient."
    runs.appendleft(run)
    db.save_json("runs", run["id"], pid, run)
    await broadcast("agent_run", run)
    await broadcast("status", {"patient_id": pid, **status[pid]})
    return run


def route(urgency: str) -> tuple[list, bool]:
    """Who to notify. With no nurse checked in at a dock, the doctor is told straight away."""
    to = {"low": [], "medium": ["Nurse"], "high": ["Nurse", "Doctor"]}[urgency]
    no_nurse = not auth.on_duty()
    if to and no_nurse and "Doctor" not in to:
        to = to + ["Doctor"]
    return to, no_nurse


async def raise_alert(p: dict, run: dict) -> int:
    d = run["decision"]
    a = open_alert(p["id"])
    rank = {"low": 0, "medium": 1, "high": 2}
    to, no_nurse = route(d["urgency"])
    if a:
        a["last_run"] = run["id"]
        if rank[d["urgency"]] > rank[a["urgency"]]:
            a.update({"urgency": d["urgency"], "upgraded": True, "acknowledged": False, "ack_time": None,
                      "ack_by": None, "reason": d["reason"], "action": d["action"], "decided_by": d["decided_by"],
                      "findings": [f["text"] for f in run["findings"]], "context": run["context"],
                      "vitals": run["vitals"], "updated": time.time()})
            a["sent_to"] = sorted(set(a["sent_to"]) | set(to), key=["Nurse", "Doctor"].index)
            a["no_nurse_on_duty"] = a.get("no_nurse_on_duty") or no_nurse
            a["family_draft"] = draft_family_message(p, a)
            save_alert(a)
            await broadcast("alert", a)
            await push_care(p["id"])
        else:
            save_alert(a)
        return a["id"]
    counters["alert"] += 1
    now = time.time()
    a = {
        "id": counters["alert"], "patient_id": p["id"], "patient_name": p["name"], "bed": p["bed"],
        "created": now, "updated": now, "urgency": d["urgency"], "reason": d["reason"],
        "action": d["action"], "decided_by": d["decided_by"], "findings": [f["text"] for f in run["findings"]],
        "context": run["context"], "vitals": run["vitals"], "sent_to": to, "no_nurse_on_duty": no_nurse,
        "acknowledged": False, "ack_time": None, "ack_by": None, "escalated": False, "upgraded": False,
        "resolved": False, "first_run": run["id"], "last_run": run["id"], "family_sent": False,
        "caretakers_alerted": len(caretakers(p["id"])),
    }
    a["family_draft"] = draft_family_message(p, a)
    alerts.insert(0, a)
    trim(alerts, keep_if=lambda x: not x["resolved"])
    save_alert(a)
    status[p["id"]]["state"] = "Alert"
    db.audit("WardWatch AI", "alert", f"{p['id']} {d['urgency']} -> {', '.join(to)}")
    await broadcast("alert", a)
    await push_care(p["id"])
    return a["id"]


# ---------------------------------------------------------------- loops
async def monitoring_loop():
    calm_ticks: dict[str, int] = {}
    while True:
        await asyncio.sleep(settings["tick"])
        if not settings["running"]:
            continue
        now = time.time()
        batch, rows = [], []
        for pid, mon in list(monitors.items()):
            if pid not in patients:
                continue
            v = mon.step()
            v["t"] = now
            history[pid].append(v)
            rows.append((pid, now, v["hr"], v["spo2"], v["sbp"], v["rr"], v["temp"]))
            findings = find_concerns(v, settings["screen"], patients[pid]["baseline"])
            if not findings and safety_rules(v):
                findings = find_abnormal(v, settings["screen"])
            st = status[pid]
            st["news2"] = news2(v)
            a = open_alert(pid)
            if findings:
                calm_ticks[pid] = 0
            else:
                calm_ticks[pid] = calm_ticks.get(pid, 0) + 1
                # resolve an open alert once the patient has been in range for 3 readings
                if a and calm_ticks[pid] >= 3:
                    a["resolved"] = True
                    a["resolved_time"] = now
                    save_alert(a)
                    await broadcast("alert", a)
                    await push_care(pid)
                    a = None
            st["state"] = "Alert" if a else ("Watching" if findings else "Stable")
            if not findings and not a and calm_ticks[pid] >= 3:
                st["note"] = "All vitals normal for this patient."
            batch.append({"patient_id": pid, "vitals": v, "abnormal": [f["vital"] for f in findings],
                          "status": dict(st)})
            if findings and now - last_check.get(pid, 0) >= settings["agent_cooldown"] and pid not in in_flight:
                last_check[pid] = now
                asyncio.create_task(run_agent(pid, {k: v[k] for k in ("hr", "spo2", "sbp", "rr", "temp")}))
        if rows:
            try:
                db.add_vitals(rows)
            except Exception as e:
                print("could not save vitals:", e)
        await broadcast("vitals", batch)


async def escalation_loop():
    while True:
        await asyncio.sleep(1)
        now = time.time()
        for a in list(alerts):
            if (a["urgency"] == "medium" and not a["acknowledged"] and not a["escalated"] and not a["resolved"]
                    and now - a["created"] >= settings["escalate_after"]):
                a["escalated"] = True
                a["escalated_time"] = now
                if "Doctor" not in a["sent_to"]:
                    a["sent_to"].append("Doctor")
                p = patients.get(a["patient_id"])
                if p and not a["family_sent"]:
                    a["family_draft"] = draft_family_message(p, a)
                save_alert(a)
                db.audit("WardWatch", "escalated", f"alert {a['id']} {a['patient_id']} -> Doctor")
                await broadcast("alert", a)
                await push_care(a["patient_id"])


async def model_loop():
    global model_info
    while True:
        info = await asyncio.to_thread(model_status, settings["model"])
        if info != model_info:
            model_info = info
            await broadcast("model", model_info)
        await asyncio.sleep(10)


async def maintenance_loop():
    while True:
        try:
            await asyncio.to_thread(db.prune)
        except Exception as e:
            print("prune failed:", e)
        await asyncio.sleep(3600)


# ---------------------------------------------------------------- start-up
def load_from_db():
    saved = db.get_meta("settings")
    if saved:
        s = json.loads(saved)
        for k in settings:
            if k in s:
                settings[k] = s[k]
        for k in DEFAULT_SCREEN:
            settings["screen"].setdefault(k, list(DEFAULT_SCREEN[k]))
    if os.environ.get("WARDWATCH_MODEL"):
        settings["model"] = os.environ["WARDWATCH_MODEL"]
    model_info["model"] = settings["model"]

    if not db.q1("SELECT id FROM patients LIMIT 1"):
        now = time.time()
        for p in json.loads((DATA / "patients.json").read_text(encoding="utf-8")):
            db.x("INSERT INTO patients (id, data, active, admitted) VALUES (?, ?, 1, ?)", p["id"], json.dumps(p), now)
    for r in db.q("SELECT data FROM patients WHERE active = 1 ORDER BY admitted, rowid"):
        add_patient_internal(json.loads(r["data"]))

    alerts.extend(db.load_json("alerts", limit=KEEP_IN_MEMORY))
    family_updates.extend(db.load_json("messages", limit=KEEP_IN_MEMORY))
    requests_.extend(db.load_json("requests", limit=KEEP_IN_MEMORY))
    for run in reversed(db.load_json("runs", limit=MAX_RUNS)):
        runs.appendleft(run)
    counters.update(alert=db.max_id("alerts"), run=db.max_id("runs"), family=db.max_id("messages"),
                    request=db.max_id("requests"), decisions=sum(1 for r in runs if r.get("decision")))
    for a in alerts:
        if not a["resolved"] and a["patient_id"] in status:
            status[a["patient_id"]]["state"] = "Alert"

    lines = auth.seed({p["id"]: {**p.get("family", {}), "patient": p["name"]} for p in patients.values()})
    if lines:
        cred = DATA / "credentials.txt" if db.DB_PATH.resolve() == (DATA / "wardwatch.db").resolve() \
            else db.DB_PATH.with_name(db.DB_PATH.name + ".credentials.txt")
        cred.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("\n".join(["", *lines, "", f"(saved to {cred})", ""]))


def phone_urls() -> list[str]:
    """Addresses phones on the same network can use: the computer's fixed .local name, then today's IP."""
    import socket
    import subprocess
    port = os.environ.get("WARDWATCH_PORT", "8000")
    urls = []
    try:  # macOS Bonjour name, the same on every Wi-Fi
        name = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=2).stdout.strip()
        if name:
            urls.append(f"http://{name}.local:{port}")
    except Exception:
        pass
    try:  # current IP (changes with the network)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            urls.append(f"http://{s.getsockname()[0]}:{port}")
    except Exception:
        pass
    return urls


@asynccontextmanager
async def lifespan(app: FastAPI):
    global kb, agent
    db.init()
    print("WardWatch: building ChromaDB knowledge base (first start downloads the embedding model)...")
    kb = KnowledgeBase()
    kb.load_guidelines()
    load_from_db()
    agent = WardAgent(kb, get_settings)
    print(f"WardWatch: {len(patients)} patients, {kb.count()} passages in ChromaDB, database {db.DB_PATH.name}. "
          f"Model: {settings['model']}")
    tasks = [asyncio.create_task(f()) for f in (monitoring_loop, escalation_loop, model_loop, maintenance_loop)]
    host = os.environ.get("WARDWATCH_HOST", "127.0.0.1")
    print(f"WardWatch is running: open http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:"
          f"{os.environ.get('WARDWATCH_PORT', '8000')}")
    if host in ("0.0.0.0", "::"):
        for url in phone_urls():
            print(f"  On phones (same Wi-Fi): {url}/care")
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="WardWatch", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


# ---------------------------------------------------------------- pages
PUBLIC_PAGES = {"/": "welcome.html", "/login": "login.html", "/dock": "dock.html", "/care": "care.html"}
STAFF_PAGES = {"/overview": ("index.html", STAFF), "/dashboard": ("dashboard.html", STAFF),
               "/patient": ("patient.html", STAFF), "/agent": ("agent.html", STAFF),
               "/simulator": ("simulator.html", ("admin",)), "/admin": ("admin.html", ("admin",))}
NO_CACHE = {"Cache-Control": "no-store"}


def _public(name):
    return lambda: FileResponse(STATIC / name, headers=NO_CACHE)


def _staff(path, name, roles):
    def page(request: Request):
        p = auth.principal_from_token("staff", request.cookies.get(auth.COOKIES["staff"]))
        if not p:
            nxt = path + (f"?{request.url.query}" if request.url.query else "")
            return RedirectResponse(f"/login?next={quote(nxt)}", status_code=303)
        if p["role"] not in roles:
            return RedirectResponse("/dashboard", status_code=303)
        return FileResponse(STATIC / name, headers=NO_CACHE)
    return page


for _path, _file in PUBLIC_PAGES.items():
    app.add_api_route(_path, _public(_file), methods=["GET"], include_in_schema=False)
for _path, (_file, _roles) in STAFF_PAGES.items():
    app.add_api_route(_path, _staff(_path, _file, _roles), methods=["GET"], include_in_schema=False)


# ---------------------------------------------------------------- sign in / out
@app.post("/api/login")
def api_login(body: dict, request: Request, response: Response):
    key = f"login:{auth.client_ip(request)}"
    auth.check_rate(key, 8, 600)
    username = str(body.get("username") or "").strip().lower()
    u = db.q1("SELECT * FROM users WHERE username = ? AND active = 1 AND role IN ('admin', 'doctor')", username)
    if not u or not db.verify_password(str(body.get("password") or ""), u["password_hash"]):
        auth.fail(key)
        db.audit(username or "?", "login_failed", auth.client_ip(request))
        raise HTTPException(401, "Wrong username or password.")
    auth.set_cookie(response, request, "staff", auth.create_session("staff", auth.client_ip(request), user_id=u["id"]))
    db.audit(auth.staff_label(u), "login", auth.client_ip(request))
    return {"ok": True, "role": u["role"], "name": u["name"]}


@app.post("/api/logout")
def api_logout(request: Request, response: Response):
    kind = request.headers.get("x-ww-as") or "staff"
    if kind not in auth.COOKIES:
        raise HTTPException(400, "unknown session type")
    p = auth.principal(request)
    auth.end_session(request.cookies.get(auth.COOKIES[kind]))
    response.delete_cookie(auth.COOKIES[kind], path="/")
    if p:
        db.audit(p["label"], "logout" if kind != "dock" else "dock_unpaired", "")
        if kind == "dock" and not db.q1("SELECT 1 FROM sessions WHERE kind = 'dock' AND dock_id = ?", p["dock_id"]):
            db.x("UPDATE docks SET paired = 0 WHERE id = ?", p["dock_id"])  # admin now sees "not paired"
    return {"ok": True}


@app.get("/api/me")
def api_me(request: Request):
    p = auth.principal(request)
    if not p:
        raise HTTPException(401, "Please sign in.")
    return p


@app.post("/api/me/password")
def api_change_password(body: dict, p=Depends(need(*STAFF))):
    u = db.q1("SELECT * FROM users WHERE id = ?", p["user_id"])
    if not db.verify_password(str(body.get("old") or ""), u["password_hash"]):
        raise HTTPException(403, "Current password is wrong.")
    new = str(body.get("new") or "")
    if len(new) < 8:
        raise HTTPException(400, "New password must be at least 8 characters.")
    db.x("UPDATE users SET password_hash = ? WHERE id = ?", db.hash_password(new), u["id"])
    db.audit(p["label"], "password_changed", "")
    return {"ok": True}


# ---------------------------------------------------------------- nurse dock
@app.post("/api/dock/pair")
def api_dock_pair(body: dict, request: Request, response: Response):
    key = f"pair:{auth.client_ip(request)}"
    auth.check_rate(key, 6, 600)
    code = "".join(c for c in str(body.get("code") or "") if c.isdigit())
    d = db.q1("SELECT * FROM docks WHERE pair_lookup = ? AND active = 1 AND pair_expires > ?",
              db.lookup("pair", code), time.time())
    if len(code) != 6 or not d:
        auth.fail(key)
        db.audit(auth.client_ip(request), "dock_pair_failed", "")
        raise HTTPException(403, "Pairing code not valid or expired. Ask the admin for a new one.")
    db.x("UPDATE docks SET paired = 1, pair_lookup = NULL, pair_expires = NULL, last_seen = ? WHERE id = ?",
         time.time(), d["id"])
    auth.set_cookie(response, request, "dock", auth.create_session("dock", auth.client_ip(request), dock_id=d["id"]))
    db.audit(d["name"], "dock_paired", auth.client_ip(request))
    return {"ok": True, "name": d["name"]}


@app.post("/api/dock/shift")
async def api_dock_shift(body: dict, p=Depends(need("dock"))):
    key = f"pin:dock{p['dock_id']}"
    auth.check_rate(key, 8, 300)
    u = auth.user_by_pin(str(body.get("pin") or ""))
    if not u or u["role"] != "nurse":
        auth.fail(key)
        raise HTTPException(403, "PIN not recognised as a nurse.")
    open_shift = next((s for s in auth.on_duty() if s["user_id"] == u["id"]), None)
    now = time.time()
    db.x("UPDATE shifts SET ended = ? WHERE user_id = ? AND ended IS NULL", now, u["id"])  # also closes stale shifts
    if open_shift:
        action = "out"
    else:
        db.x("INSERT INTO shifts (user_id, dock_id, started) VALUES (?, ?, ?)", u["id"], p["dock_id"], now)
        action = "in"
    db.audit(auth.staff_label(u), f"shift_{action}", p["name"])
    await broadcast("on_duty", auth.on_duty())
    return {"action": action, "name": u["name"]}


# ---------------------------------------------------------------- caretaker portal
@app.post("/api/care/login")
def api_care_login(body: dict, request: Request, response: Response):
    key = f"care:{auth.client_ip(request)}"
    auth.check_rate(key, 6, 600)
    code = auth.norm_code(str(body.get("code") or ""))
    c = db.q1("SELECT c.* FROM care_codes c JOIN patients p ON p.id = c.patient_id "
              "WHERE c.code_lookup = ? AND c.active = 1 AND p.active = 1", db.lookup("code", code))
    if len(code) != 8 or not c:
        auth.fail(key)
        db.audit(auth.client_ip(request), "care_login_failed", "")
        raise HTTPException(403, "Access code not valid. Please check the code on your pass or ask the nurse.")
    auth.set_cookie(response, request, "care", auth.create_session("care", auth.client_ip(request), code_id=c["id"]))
    db.audit(f"Caretaker {c['caretaker_name']}", "care_login", c["patient_id"])
    return {"ok": True}


def care_messages(pid):
    return [f for f in family_updates if f["patient_id"] == pid][:30]


def care_requests(pid):
    return [r for r in requests_ if r["patient_id"] == pid][:30]


@app.get("/api/care/state")
def api_care_state(p=Depends(need("caretaker"))):
    pid = p["patient_id"]
    me = db.q1("SELECT presence, presence_time FROM care_codes WHERE id = ?", p["code_id"])
    return {"me": {**p, **me}, "view": care_view(pid), "messages": care_messages(pid),
            "requests": care_requests(pid), "kinds": REQUEST_KINDS}


@app.post("/api/care/request")
async def api_care_request(body: dict, p=Depends(need("caretaker"))):
    kind = body.get("kind")
    if kind not in REQUEST_KINDS:
        raise HTTPException(400, "Choose what you need.")
    text = str(body.get("text") or "").strip()[:300]
    if kind == "other" and not text:
        raise HTTPException(400, "Please write a short message.")
    if sum(1 for r in requests_ if r.get("code_id") == p["code_id"] and r["open"]) >= 3:
        raise HTTPException(429, "You already have 3 open requests. A nurse will reply soon.")
    pid = p["patient_id"]
    counters["request"] += 1
    r = {"id": counters["request"], "patient_id": pid, "patient_name": patients[pid]["name"],
         "bed": patients[pid]["bed"], "code_id": p["code_id"], "from": p["name"], "relation": p["relation"],
         "kind": kind, "kind_label": REQUEST_KINDS[kind], "text": text, "created": time.time(), "open": True,
         "reply": None, "replied_by": None, "replied_time": None}
    requests_.insert(0, r)
    trim(requests_, keep_if=lambda x: x["open"])
    save_request(r)
    db.audit(p["label"], "care_request", f"{pid} {kind}")
    await broadcast("request", r)
    await send_care(pid, "care_request", r)
    return r


@app.post("/api/care/presence")
async def api_care_presence(body: dict, p=Depends(need("caretaker"))):
    presence = body.get("presence")
    if presence not in ("outside", "away"):
        raise HTTPException(400, "presence must be outside or away")
    db.x("UPDATE care_codes SET presence = ?, presence_time = ? WHERE id = ?", presence, time.time(), p["code_id"])
    await broadcast("caretakers", caretakers())
    return {"ok": True, "presence": presence}


# ---------------------------------------------------------------- ward state
def patient_public(p):
    return {**p, "mode": monitors[p["id"]].mode}


@app.get("/api/state")
def api_state(p=Depends(need(*VIEW))):
    return {
        "me": p,
        "patients": [patient_public(x) for x in patients.values()],
        "history": {pid: list(h) for pid, h in history.items()},
        "status": status,
        "alerts": alerts,
        "family_updates": family_updates,
        "requests": requests_,
        "caretakers": caretakers(),
        "on_duty": auth.on_duty(),
        "runs": list(runs),
        "settings": settings,
        "model": model_info,
        "modes": [{"id": m, "label": mode_label(m)} for m in MODES],
        "request_kinds": REQUEST_KINDS,
        "guidelines": kb.guideline_files if kb else {},
        "counts": {"patients": len(patients), "open_alerts": sum(1 for a in alerts if not a["resolved"]),
                   "decisions": counters["decisions"], "passages": kb.count() if kb else 0},
        "server_time": time.time(),
    }


@app.get("/api/public/summary")
def api_public_summary():
    """Counts only, for the public welcome page. No patient data."""
    return {"patients": len(patients), "open_alerts": sum(1 for a in alerts if not a["resolved"]),
            "model": {"model": model_info.get("model"), "available": model_info.get("available")}}


# ---------------------------------------------------------------- patients
@app.post("/api/patients/{pid}/mode")
async def api_mode(pid: str, body: dict, p=Depends(need("admin"))):
    if pid not in monitors:
        raise HTTPException(404, "unknown patient")
    mode = body.get("mode", "")
    if mode not in MODES:
        raise HTTPException(400, f"mode must be one of {MODES}")
    monitors[pid].set_mode(mode)
    status[pid]["mode"] = mode
    status[pid]["mode_label"] = mode_label(mode)
    await broadcast("mode", {"patient_id": pid, "mode": mode, "label": mode_label(mode)})
    return {"ok": True}


@app.post("/api/patients/{pid}/check")
async def api_check(pid: str, p=Depends(need(*STAFF))):
    if pid not in patients:
        raise HTTPException(404, "unknown patient")
    if not history[pid]:
        raise HTTPException(409, "no reading yet")
    if pid in in_flight:
        raise HTTPException(409, "agent already running for this patient")
    v = history[pid][-1]
    run = await run_agent(pid, {k: v[k] for k in ("hr", "spo2", "sbp", "rr", "temp")}, manual=True)
    return run or {"ok": False}


@app.post("/api/patients")
async def api_add_patient(body: dict, request: Request, p=Depends(need("admin", "dock"))):
    actor, _ = auth.actor_for(p, body, request)  # at the dock a nurse confirms with their PIN
    required = ["name", "age", "gender", "bed", "diagnosis", "baseline"]
    for k in required:
        if not body.get(k) and body.get(k) != 0:
            raise HTTPException(400, f"missing {k}")
    base = body["baseline"]
    try:
        base = {k: float(base[k]) for k in ("hr", "spo2", "sbp", "rr", "temp")}
        age = int(body["age"])
    except Exception:
        raise HTTPException(400, "baseline needs hr, spo2, sbp, rr, temp and age must be a number")
    used = {int(r["id"][1:]) for r in db.q("SELECT id FROM patients") if r["id"][1:].isdigit()}
    n = max(used, default=0) + 1
    hist = body.get("history") or ""
    paras = [x.strip() for x in re.split(r"\n\s*\n", hist) if x.strip()] if isinstance(hist, str) else hist
    det = body.get("deteriorates_to") or {"spo2": base["spo2"] - 8, "hr": base["hr"] + 30, "rr": base["rr"] + 8}
    fam = body.get("family") or {}
    new = {
        "id": f"P{n}", "name": str(body["name"]).strip(), "age": age, "gender": body["gender"],
        "bed": str(body["bed"]).strip(), "diagnosis": str(body["diagnosis"]).strip(), "history": paras,
        "baseline": base, "deteriorates_to": det,
        "family": {"name": str(fam.get("name") or "Family member"), "relation": str(fam.get("relation") or "")},
    }
    db.x("INSERT INTO patients (id, data, active, admitted) VALUES (?, ?, 1, ?)", new["id"], json.dumps(new), time.time())
    await asyncio.to_thread(add_patient_internal, new)
    db.audit(actor, "patient_added", f"{new['id']} {new['name']}")
    await broadcast("patients", [patient_public(x) for x in patients.values()])
    return new


@app.post("/api/patients/{pid}/discharge")
async def api_discharge(pid: str, p=Depends(need(*STAFF))):
    if pid not in patients:
        raise HTTPException(404, "unknown patient")
    now = time.time()
    db.x("UPDATE patients SET active = 0, discharged = ? WHERE id = ?", now, pid)
    db.x("UPDATE care_codes SET active = 0 WHERE patient_id = ?", pid)
    db.x("DELETE FROM sessions WHERE kind = 'care' AND code_id IN (SELECT id FROM care_codes WHERE patient_id = ?)", pid)
    for a in alerts:
        if a["patient_id"] == pid and not a["resolved"]:
            a.update(resolved=True, resolved_time=now, discharged=True)
            save_alert(a)
            await broadcast("alert", a)
    for r in requests_:
        if r["patient_id"] == pid and r["open"]:
            r.update(open=False, reply="Patient discharged.", replied_time=now, replied_by=p["label"])
            save_request(r)
            await broadcast("request", r)
    await send_care(pid, "care_ended", {"reason": "discharged"})
    await close_where(lambda c: c["kind"] == "care" and c["patient_id"] == pid)
    name = patients[pid]["name"]
    for d in (patients, monitors, history, status, last_check, care_last):
        d.pop(pid, None)
    if kb:
        await asyncio.to_thread(kb.remove_patient, pid)
    db.audit(p["label"], "patient_discharged", f"{pid} {name}")
    await broadcast("patients", [patient_public(x) for x in patients.values()])
    await broadcast("caretakers", caretakers())
    return {"ok": True}


# ---------------------------------------------------------------- caretaker access codes
@app.get("/api/patients/{pid}/caretakers")
def api_caretakers(pid: str, p=Depends(need(*VIEW))):
    if pid not in patients:
        raise HTTPException(404, "unknown patient")
    return caretakers(pid)


@app.post("/api/patients/{pid}/caretakers")
async def api_issue_code(pid: str, body: dict, request: Request, p=Depends(need(*VIEW))):
    if pid not in patients:
        raise HTTPException(404, "unknown patient")
    actor, _ = auth.actor_for(p, body, request)
    name = str(body.get("name") or "").strip()[:60]
    if not name:
        raise HTTPException(400, "Caretaker name is required.")
    phone = re.sub(r"[\s()-]", "", str(body.get("phone") or ""))
    phone = re.sub(r"^(\+?91|0)(?=[6-9]\d{9}$)", "", phone)  # accept +91 / 0 prefix
    if phone and not re.fullmatch(r"[6-9]\d{9}", phone):
        raise HTTPException(400, "Phone must be a 10-digit mobile number (starting with 6, 7, 8 or 9).")
    if len(caretakers(pid)) >= 4:
        raise HTTPException(409, "This patient already has 4 caretaker passes. Revoke one first.")
    code = auth.new_code()
    cid = db.x("INSERT INTO care_codes (patient_id, code_lookup, caretaker_name, relation, phone, created, created_by) "
               "VALUES (?, ?, ?, ?, ?, ?, ?)", pid, db.lookup("code", auth.norm_code(code)), name,
               str(body.get("relation") or "").strip()[:30], phone,
               time.time(), actor)
    db.audit(actor, "care_code_issued", f"{pid} for {name}")
    await broadcast("caretakers", caretakers())
    pt = patients[pid]
    return {"id": cid, "code": code, "name": name, "patient": pt["name"], "bed": pt["bed"], "issued_by": actor}


@app.post("/api/caretakers/{cid}/revoke")
async def api_revoke_code(cid: int, body: dict, request: Request, p=Depends(need(*VIEW))):
    c = db.q1("SELECT * FROM care_codes WHERE id = ? AND active = 1", cid)
    if not c:
        raise HTTPException(404, "unknown caretaker pass")
    actor, _ = auth.actor_for(p, body, request)
    db.x("UPDATE care_codes SET active = 0 WHERE id = ?", cid)
    db.x("DELETE FROM sessions WHERE kind = 'care' AND code_id = ?", cid)
    await send_care(c["patient_id"], "care_ended", {"reason": "revoked", "code_id": cid})
    await close_where(lambda x: x["kind"] == "care" and x["code_id"] == cid)
    db.audit(actor, "care_code_revoked", f"{c['patient_id']} {c['caretaker_name']}")
    await broadcast("caretakers", caretakers())
    return {"ok": True}


# ---------------------------------------------------------------- alerts, family updates, requests
def _alert(aid: int):
    for a in alerts:
        if a["id"] == aid:
            return a
    raise HTTPException(404, "unknown alert")


@app.post("/api/alerts/{aid}/acknowledge")
async def api_ack(aid: int, request: Request, body: dict | None = None, p=Depends(need(*VIEW))):
    a = _alert(aid)
    actor, _ = auth.actor_for(p, body or {}, request)
    if a["resolved"]:
        raise HTTPException(409, "This alert is already resolved.")
    a["acknowledged"] = True
    a["ack_time"] = time.time()
    a["ack_by"] = actor
    save_alert(a)
    db.audit(actor, "alert_acknowledged", f"alert {aid} {a['patient_id']}")
    await broadcast("alert", a)
    await push_care(a["patient_id"])
    return a


@app.post("/api/alerts/{aid}/family")
async def api_family(aid: int, body: dict, request: Request, p=Depends(need(*VIEW))):
    a = _alert(aid)
    msg = (body.get("message") or "").strip()[:1000]
    if not msg:
        raise HTTPException(400, "message required")
    if a["patient_id"] not in patients:
        raise HTTPException(409, "patient has been discharged")
    actor, _ = auth.actor_for(p, body, request)
    pt = patients[a["patient_id"]]
    counters["family"] += 1
    f = {"id": counters["family"], "alert_id": aid, "patient_id": pt["id"], "patient_name": pt["name"],
         "to": pt.get("family", {}), "caretakers": [c["name"] for c in caretakers(pt["id"])],
         "message": msg, "approved_by": actor, "approved_time": time.time()}
    family_updates.insert(0, f)
    trim(family_updates)
    db.save_json("messages", f["id"], pt["id"], f)
    a["family_sent"] = True
    a["family_draft"] = msg
    save_alert(a)
    db.audit(actor, "family_update_sent", f"alert {aid} {pt['id']}")
    await broadcast("family", f)
    await broadcast("alert", a)
    await send_care(pt["id"], "care_message", f)
    return f


@app.post("/api/requests/{rid}/reply")
async def api_reply(rid: int, body: dict, request: Request, p=Depends(need(*VIEW))):
    r = next((x for x in requests_ if x["id"] == rid), None)
    if not r:
        raise HTTPException(404, "unknown request")
    if not r["open"]:
        raise HTTPException(409, "already answered")
    actor, _ = auth.actor_for(p, body, request)
    r.update(open=False, reply=(str(body.get("reply") or "").strip()[:300] or "A nurse will come to speak with you."),
             replied_by=actor, replied_time=time.time())
    save_request(r)
    db.audit(actor, "request_answered", f"request {rid} {r['patient_id']}")
    await broadcast("request", r)
    await send_care(r["patient_id"], "care_request", r)
    return r


# ---------------------------------------------------------------- settings, search
@app.post("/api/settings")
async def api_settings(body: dict, p=Depends(need("admin"))):
    for k in ("tick", "agent_cooldown", "escalate_after"):
        if k in body:
            settings[k] = max(0.5 if k == "tick" else 1.0, float(body[k]))
    if "running" in body:
        settings["running"] = bool(body["running"])
    if body.get("model"):
        settings["model"] = str(body["model"]).strip()
        asyncio.create_task(_refresh_model())
    if "screen" in body:
        for k, rng in body["screen"].items():
            if k in settings["screen"] and len(rng) == 2 and float(rng[0]) < float(rng[1]):
                settings["screen"][k] = [float(rng[0]), float(rng[1])]
    save_settings()
    if set(body) - {"running"}:
        db.audit(p["label"], "settings_changed", ", ".join(sorted(body)))
    await broadcast("settings", settings)
    return settings


async def _refresh_model():
    global model_info
    model_info = await asyncio.to_thread(model_status, settings["model"])
    await broadcast("model", model_info)


@app.post("/api/search")
async def api_search(body: dict, p=Depends(need(*STAFF))):
    q = (body.get("question") or "").strip()
    if not q:
        raise HTTPException(400, "question required")
    return await asyncio.to_thread(kb.search, body.get("patient_id") or None, q, 2, 4)


# ---------------------------------------------------------------- admin: staff, docks, audit
@app.get("/api/admin/overview")
def api_admin_overview(p=Depends(need("admin"))):
    users = db.q("SELECT id, username, name, role, active, created, password_hash IS NOT NULL AS has_password, "
                 "pin_lookup IS NOT NULL AS has_pin FROM users ORDER BY role, name")
    docks = db.q("SELECT id, name, paired, active, created, last_seen, "
                 "(pair_lookup IS NOT NULL AND pair_expires > ?) AS pairing_open FROM docks ORDER BY id", time.time())
    discharged = [json.loads(r["data"]) | {"discharged": r["discharged"]}
                  for r in db.q("SELECT data, discharged FROM patients WHERE active = 0 ORDER BY discharged DESC LIMIT 50")]
    return {"users": users, "docks": docks, "on_duty": auth.on_duty(),
            "audit": db.q("SELECT * FROM audit ORDER BY id DESC LIMIT 300"),
            "discharged": [{"id": d["id"], "name": d["name"], "bed": d["bed"], "discharged": d["discharged"]}
                           for d in discharged]}


@app.post("/api/admin/users")
def api_add_user(body: dict, p=Depends(need("admin"))):
    role = body.get("role")
    name = str(body.get("name") or "").strip()[:60]
    if role not in ("admin", "doctor", "nurse") or not name:
        raise HTTPException(400, "name and role (admin, doctor or nurse) are required")
    username, password, pin = None, None, None
    if role in ("admin", "doctor"):
        username = str(body.get("username") or "").strip().lower()
        password = str(body.get("password") or "")
        if not re.fullmatch(r"[a-z0-9._-]{3,30}", username):
            raise HTTPException(400, "username: 3-30 letters, digits, dot, dash or underscore")
        if len(password) < 8:
            raise HTTPException(400, "password must be at least 8 characters")
        if db.q1("SELECT id FROM users WHERE username = ?", username):
            raise HTTPException(409, "username already taken")
    if role in ("doctor", "nurse"):
        pin = auth.new_pin()
    uid = db.x("INSERT INTO users (username, name, role, password_hash, pin_lookup, created) VALUES (?, ?, ?, ?, ?, ?)",
               username, name, role, db.hash_password(password) if password else None,
               db.lookup("pin", pin) if pin else None, time.time())
    db.audit(p["label"], "user_added", f"{role} {name}")
    return {"id": uid, "name": name, "role": role, "username": username, "pin": pin}


@app.post("/api/admin/users/{uid}")
async def api_update_user(uid: int, body: dict, p=Depends(need("admin"))):
    u = db.q1("SELECT * FROM users WHERE id = ?", uid)
    if not u:
        raise HTTPException(404, "unknown user")
    action = body.get("action")
    out = {"ok": True}
    if action == "reset_pin":
        if u["role"] == "admin":
            raise HTTPException(400, "admins do not use a PIN")
        out["pin"] = auth.new_pin()
        db.x("UPDATE users SET pin_lookup = ? WHERE id = ?", db.lookup("pin", out["pin"]), uid)
    elif action == "reset_password":
        if u["role"] == "nurse":
            raise HTTPException(400, "nurses sign in at the dock with a PIN only")
        pw = str(body.get("password") or "")
        if len(pw) < 8:
            raise HTTPException(400, "password must be at least 8 characters")
        db.x("UPDATE users SET password_hash = ? WHERE id = ?", db.hash_password(pw), uid)
        db.x("DELETE FROM sessions WHERE kind = 'staff' AND user_id = ?", uid)
    elif action in ("deactivate", "activate"):
        if uid == p["user_id"]:
            raise HTTPException(400, "you cannot deactivate yourself")
        db.x("UPDATE users SET active = ? WHERE id = ?", int(action == "activate"), uid)
        if action == "deactivate":
            db.x("DELETE FROM sessions WHERE kind = 'staff' AND user_id = ?", uid)
            db.x("UPDATE shifts SET ended = ? WHERE user_id = ? AND ended IS NULL", time.time(), uid)
            await close_where(lambda x: x["kind"] == "staff" and x.get("user_id") == uid)
            await broadcast("on_duty", auth.on_duty())
    else:
        raise HTTPException(400, "unknown action")
    db.audit(p["label"], f"user_{action}", f"{u['role']} {u['name']}")
    return out


@app.post("/api/admin/docks")
def api_add_dock(body: dict, p=Depends(need("admin"))):
    name = str(body.get("name") or "").strip()[:60]
    if not name:
        raise HTTPException(400, "dock name required")
    code = f"{secrets.randbelow(10 ** 6):06d}"
    did = db.x("INSERT INTO docks (name, pair_lookup, pair_expires, created) VALUES (?, ?, ?, ?)",
               name, db.lookup("pair", code), time.time() + auth.PAIR_TTL, time.time())
    db.audit(p["label"], "dock_added", name)
    return {"id": did, "name": name, "code": code, "expires_in": auth.PAIR_TTL}


@app.post("/api/admin/docks/{did}")
async def api_update_dock(did: int, body: dict, p=Depends(need("admin"))):
    d = db.q1("SELECT * FROM docks WHERE id = ?", did)
    if not d:
        raise HTTPException(404, "unknown dock")
    action = body.get("action")
    db.x("DELETE FROM sessions WHERE kind = 'dock' AND dock_id = ?", did)
    await close_where(lambda x: x["kind"] == "dock" and x.get("dock_id") == did)
    out = {"ok": True}
    if action == "new_code":
        out["code"] = f"{secrets.randbelow(10 ** 6):06d}"
        out["expires_in"] = auth.PAIR_TTL
        db.x("UPDATE docks SET active = 1, paired = 0, pair_lookup = ?, pair_expires = ? WHERE id = ?",
             db.lookup("pair", out["code"]), time.time() + auth.PAIR_TTL, did)
    elif action == "revoke":
        db.x("UPDATE docks SET active = 0, paired = 0, pair_lookup = NULL WHERE id = ?", did)
    else:
        raise HTTPException(400, "unknown action")
    db.audit(p["label"], f"dock_{action}", d["name"])
    return out


# ---------------------------------------------------------------- websocket
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    kind = ws.query_params.get("as", "staff")
    origin = ws.headers.get("origin")
    same_origin = not origin or urlparse(origin).netloc == ws.headers.get("host")
    p = auth.principal_from_token(kind, ws.cookies.get(auth.COOKIES.get(kind, ""))) if same_origin else None
    await ws.accept()
    if not p:
        await ws.close(code=4401)
        return
    clients[ws] = p
    try:
        if p["kind"] == "care":
            await ws.send_text(json.dumps({"type": "care_status", "data": care_view(p["patient_id"])}))
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        clients.pop(ws, None)


if __name__ == "__main__":
    import uvicorn

    host = os.environ.get("WARDWATCH_HOST", "127.0.0.1")
    port = int(os.environ.get("WARDWATCH_PORT", "8000"))
    uvicorn.run(app, host=host, port=port, log_level="warning", proxy_headers=True)
