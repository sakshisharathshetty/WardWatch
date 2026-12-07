"""WardWatch server: monitoring loop, AI agent runs, alerts, escalation, API and WebSocket.

Run:  python app.py    then open http://127.0.0.1:8000
"""
import asyncio
import copy
import json
import os
import re
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from agent import DEFAULT_SCREEN, WardAgent, find_abnormal, model_status, news2
from knowledge import KnowledgeBase
from simulator import MODES, SPIKES, Monitor, mode_label

ROOT = Path(__file__).parent
STATIC = ROOT / "static"
HISTORY_LEN = 120
MAX_RUNS = 100

# ---------------------------------------------------------------- state
settings = {
    "running": True,
    "tick": 2.0,             # seconds between readings
    "agent_cooldown": 15.0,  # min seconds between agent runs for the same patient
    "escalate_after": 60.0,  # seconds before an unacknowledged MEDIUM alert goes to the doctor
    "model": os.environ.get("WARDWATCH_MODEL", "granite4.1:3b"),
    "screen": copy.deepcopy(DEFAULT_SCREEN),
}

patients: dict[str, dict] = {}
monitors: dict[str, Monitor] = {}
history: dict[str, deque] = {}
status: dict[str, dict] = {}
alerts: list[dict] = []
family_updates: list[dict] = []
runs: deque = deque(maxlen=MAX_RUNS)
last_check: dict[str, float] = {}
in_flight: set[str] = set()
model_info: dict = {"ollama": False, "model": settings["model"], "available": False, "installed": []}
counters = {"alert": 0, "run": 0, "family": 0, "decisions": 0}

kb: KnowledgeBase | None = None
agent: WardAgent | None = None
clients: set[WebSocket] = set()


def get_settings():
    return copy.deepcopy(settings)


def add_patient_internal(p: dict):
    patients[p["id"]] = p
    monitors[p["id"]] = Monitor(p)
    history[p["id"]] = deque(maxlen=HISTORY_LEN)
    status[p["id"]] = {"state": "Stable", "note": "Monitoring started.", "news2": 0, "mode": "stable",
                       "mode_label": "Normal"}
    if kb:
        kb.add_patient(p)


def open_alert(pid: str):
    for a in alerts:
        if a["patient_id"] == pid and not a["resolved"]:
            return a
    return None


# ---------------------------------------------------------------- websocket
async def broadcast(kind: str, data):
    if not clients:
        return
    msg = json.dumps({"type": kind, "data": data})
    dead = []
    for ws in list(clients):
        try:
            await ws.send_text(msg)
        except Exception:
            dead.append(ws)
    for ws in dead:
        clients.discard(ws)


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
            f"Please call the ward if you have any questions.")


# ---------------------------------------------------------------- agent handling
async def run_agent(pid: str, vitals: dict, manual=False):
    if pid in in_flight:
        return None
    in_flight.add(pid)
    last_check[pid] = time.time()
    p = patients[pid]
    try:
        state = await asyncio.to_thread(agent.run, p, vitals)
    except Exception as e:
        in_flight.discard(pid)
        print("agent error:", e)
        return None
    in_flight.discard(pid)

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
        status[pid]["note"] = "All vitals inside screening ranges."
    runs.appendleft(run)
    await broadcast("agent_run", run)
    await broadcast("status", {"patient_id": pid, **status[pid]})
    return run


async def raise_alert(p: dict, run: dict) -> int:
    d = run["decision"]
    a = open_alert(p["id"])
    rank = {"low": 0, "medium": 1, "high": 2}
    if a:
        a["last_run"] = run["id"]
        if rank[d["urgency"]] > rank[a["urgency"]]:
            a.update({"urgency": d["urgency"], "upgraded": True, "acknowledged": False, "ack_time": None,
                      "reason": d["reason"], "action": d["action"], "decided_by": d["decided_by"],
                      "findings": [f["text"] for f in run["findings"]], "context": run["context"],
                      "vitals": run["vitals"], "updated": time.time()})
            a["sent_to"] = sorted(set(a["sent_to"]) | set(d["notify"]), key=["Nurse", "Doctor"].index)
            a["family_draft"] = draft_family_message(p, a)
            await broadcast("alert", a)
        return a["id"]
    counters["alert"] += 1
    a = {
        "id": counters["alert"], "patient_id": p["id"], "patient_name": p["name"], "bed": p["bed"],
        "created": time.time(), "updated": time.time(), "urgency": d["urgency"], "reason": d["reason"],
        "action": d["action"], "decided_by": d["decided_by"], "findings": [f["text"] for f in run["findings"]],
        "context": run["context"], "vitals": run["vitals"], "sent_to": list(d["notify"]),
        "acknowledged": False, "ack_time": None, "escalated": False, "upgraded": False, "resolved": False,
        "first_run": run["id"], "last_run": run["id"], "family_sent": False,
    }
    a["family_draft"] = draft_family_message(p, a)
    alerts.insert(0, a)
    status[p["id"]]["state"] = "Alert"
    await broadcast("alert", a)
    return a["id"]


# ---------------------------------------------------------------- loops
async def monitoring_loop():
    calm_ticks: dict[str, int] = {}
    while True:
        await asyncio.sleep(settings["tick"])
        if not settings["running"]:
            continue
        now = time.time()
        batch = []
        for pid, mon in list(monitors.items()):
            v = mon.step()
            v["t"] = now
            history[pid].append(v)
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
                    await broadcast("alert", a)
                    a = None
            st["state"] = "Alert" if a else ("Watching" if findings else "Stable")
            if not findings and not a and calm_ticks[pid] >= 3:
                st["note"] = "All vitals inside screening ranges."
            batch.append({"patient_id": pid, "vitals": v, "abnormal": [f["vital"] for f in findings],
                          "status": dict(st)})
            if findings and now - last_check.get(pid, 0) >= settings["agent_cooldown"] and pid not in in_flight:
                last_check[pid] = now
                asyncio.create_task(run_agent(pid, {k: v[k] for k in ("hr", "spo2", "sbp", "rr", "temp")}))
        await broadcast("vitals", batch)


async def escalation_loop():
    while True:
        await asyncio.sleep(1)
        now = time.time()
        for a in alerts:
            if (a["urgency"] == "medium" and not a["acknowledged"] and not a["escalated"] and not a["resolved"]
                    and now - a["created"] >= settings["escalate_after"]):
                a["escalated"] = True
                a["escalated_time"] = now
                if "Doctor" not in a["sent_to"]:
                    a["sent_to"].append("Doctor")
                a["family_draft"] = draft_family_message(patients[a["patient_id"]], a) if not a["family_sent"] else a["family_draft"]
                await broadcast("alert", a)


async def model_loop():
    global model_info
    while True:
        info = await asyncio.to_thread(model_status, settings["model"])
        if info != model_info:
            model_info = info
            await broadcast("model", model_info)
        await asyncio.sleep(10)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global kb, agent
    print("WardWatch: building ChromaDB knowledge base (first start downloads the embedding model)...")
    kb = KnowledgeBase()
    kb.load_guidelines()
    for p in json.loads((ROOT / "data" / "patients.json").read_text(encoding="utf-8")):
        add_patient_internal(p)
    agent = WardAgent(kb, get_settings)
    print(f"WardWatch: {len(patients)} patients, {kb.count()} passages in ChromaDB. Model: {settings['model']}")
    tasks = [asyncio.create_task(f()) for f in (monitoring_loop, escalation_loop, model_loop)]
    print("WardWatch is running: open http://127.0.0.1:8000")
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="WardWatch", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

PAGES = {"/": "index.html", "/dashboard": "dashboard.html", "/patient": "patient.html",
         "/simulator": "simulator.html", "/agent": "agent.html", "/admin": "admin.html"}


def _page(name):
    return lambda: FileResponse(STATIC / name)


for _path, _file in PAGES.items():
    app.add_api_route(_path, _page(_file), methods=["GET"], include_in_schema=False)


# ---------------------------------------------------------------- API
def patient_public(p):
    return {**p, "mode": monitors[p["id"]].mode}


@app.get("/api/state")
def api_state():
    return {
        "patients": [patient_public(p) for p in patients.values()],
        "history": {pid: list(h) for pid, h in history.items()},
        "status": status,
        "alerts": alerts,
        "family_updates": family_updates,
        "runs": list(runs),
        "settings": settings,
        "model": model_info,
        "modes": [{"id": m, "label": mode_label(m)} for m in MODES],
        "guidelines": kb.guideline_files if kb else {},
        "counts": {"patients": len(patients), "open_alerts": sum(1 for a in alerts if not a["resolved"]),
                   "decisions": counters["decisions"], "passages": kb.count() if kb else 0},
        "server_time": time.time(),
    }


@app.post("/api/patients/{pid}/mode")
async def api_mode(pid: str, body: dict):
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
async def api_check(pid: str):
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
async def api_add_patient(body: dict):
    required = ["name", "age", "gender", "bed", "diagnosis", "baseline"]
    for k in required:
        if not body.get(k) and body.get(k) != 0:
            raise HTTPException(400, f"missing {k}")
    base = body["baseline"]
    try:
        base = {k: float(base[k]) for k in ("hr", "spo2", "sbp", "rr", "temp")}
    except Exception:
        raise HTTPException(400, "baseline needs hr, spo2, sbp, rr, temp")
    n = 1
    while f"P{n}" in patients:
        n += 1
    hist = body.get("history") or ""
    paras = [x.strip() for x in re.split(r"\n\s*\n", hist) if x.strip()] if isinstance(hist, str) else hist
    det = body.get("deteriorates_to") or {"spo2": base["spo2"] - 8, "hr": base["hr"] + 30, "rr": base["rr"] + 8}
    p = {
        "id": f"P{n}", "name": body["name"].strip(), "age": int(body["age"]), "gender": body["gender"],
        "bed": body["bed"].strip(), "diagnosis": body["diagnosis"].strip(), "history": paras,
        "baseline": base, "deteriorates_to": det,
        "family": body.get("family") or {"name": "Family member", "relation": ""},
    }
    await asyncio.to_thread(add_patient_internal, p)
    await broadcast("patients", [patient_public(x) for x in patients.values()])
    return p


@app.post("/api/settings")
async def api_settings(body: dict):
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
    await broadcast("settings", settings)
    return settings


async def _refresh_model():
    global model_info
    model_info = await asyncio.to_thread(model_status, settings["model"])
    await broadcast("model", model_info)


@app.post("/api/search")
async def api_search(body: dict):
    q = (body.get("question") or "").strip()
    if not q:
        raise HTTPException(400, "question required")
    return await asyncio.to_thread(kb.search, body.get("patient_id") or None, q, 2, 4)


def _alert(aid: int):
    for a in alerts:
        if a["id"] == aid:
            return a
    raise HTTPException(404, "unknown alert")


@app.post("/api/alerts/{aid}/acknowledge")
async def api_ack(aid: int):
    a = _alert(aid)
    a["acknowledged"] = True
    a["ack_time"] = time.time()
    await broadcast("alert", a)
    return a


@app.post("/api/alerts/{aid}/family")
async def api_family(aid: int, body: dict):
    a = _alert(aid)
    msg = (body.get("message") or "").strip()
    if not msg:
        raise HTTPException(400, "message required")
    p = patients[a["patient_id"]]
    counters["family"] += 1
    f = {"id": counters["family"], "alert_id": aid, "patient_id": p["id"], "patient_name": p["name"],
         "to": p.get("family", {}), "message": msg, "approved_time": time.time()}
    family_updates.insert(0, f)
    a["family_sent"] = True
    a["family_draft"] = msg
    await broadcast("family", f)
    await broadcast("alert", a)
    return f


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    clients.add(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        clients.discard(ws)


if __name__ == "__main__":
    import uvicorn

    host = os.environ.get("WARDWATCH_HOST", "127.0.0.1")
    port = int(os.environ.get("WARDWATCH_PORT", "8000"))
    uvicorn.run(app, host=host, port=port, log_level="warning")
