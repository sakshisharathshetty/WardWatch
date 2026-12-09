"""End-to-end smoke test against a running WardWatch server.

Usage:  python tests/smoke_test.py [base_url] [credentials_file]
Use a throwaway database, because the test pairs the dock, triggers alerts and adds a nurse:
  WARDWATCH_DB=/tmp/ww-test.db WARDWATCH_PORT=8011 python app.py
  python tests/smoke_test.py http://127.0.0.1:8011 /tmp/ww-test.db.credentials.txt
"""
import json
import re
import sys
import time
from pathlib import Path

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
CREDS = Path(sys.argv[2] if len(sys.argv) > 2 else Path(__file__).parent.parent / "data" / "credentials.txt").read_text()

admin_pw = re.search(r"username: admin\s+password: (\S+)", CREDS).group(1)
doc_pin = re.search(r"drmeera.*PIN: (\d+)", CREDS).group(1)
pair = re.search(r"pairing code .*?: (\d{6})", CREDS).group(1)
nurse_pin = re.search(r"Nurse Anjali Nair: PIN (\d+)", CREDS).group(1)
care_code = re.search(r"P2 .*code (\S+)", CREDS).group(1)

ok = 0


def check(cond, what):
    global ok
    if not cond:
        raise SystemExit(f"FAIL: {what}")
    ok += 1
    print(f"  ok  {what}")


def c(kind):
    return httpx.Client(base_url=BASE, headers={"X-WW-As": kind}, timeout=30)


anon, staff, dock, care = c("staff"), c("staff"), c("dock"), c("care")

print("Access control")
check(anon.get("/api/state").status_code == 401, "state needs sign-in")
check(anon.get("/dashboard", follow_redirects=False).status_code == 303, "staff page redirects to login")
check(anon.get("/").status_code == 200 and anon.get("/care").status_code == 200, "public pages open")
check(anon.post("/api/login", json={"username": "admin", "password": "wrong"}).status_code == 401, "wrong password refused")
r = staff.post("/api/login", json={"username": "admin", "password": admin_pw})
check(r.status_code == 200 and r.json()["role"] == "admin", "admin login")
check(staff.get("/dashboard").status_code == 200, "admin sees dashboard")
st = staff.get("/api/state").json()
check(len(st["patients"]) >= 4 and st["me"]["role"] == "admin", "admin reads ward state")

print("Nurse dock")
check(dock.post("/api/dock/pair", json={"code": "000000"}).status_code == 403, "bad pairing code refused")
check(dock.post("/api/dock/pair", json={"code": pair}).status_code == 200, "dock paired")
check(c("dock").post("/api/dock/pair", json={"code": pair}).status_code == 403, "pairing code is single-use")
check(dock.get("/api/state").json()["me"]["role"] == "dock", "dock reads ward state")
check(dock.post("/api/settings", json={"tick": 1}).status_code == 403, "dock cannot change settings")
r = dock.post("/api/dock/shift", json={"pin": nurse_pin})
check(r.status_code == 200 and r.json()["action"] == "in", "nurse checks in with PIN")
check(any(s["name"] == "Anjali Nair" for s in dock.get("/api/state").json()["on_duty"]), "nurse is on duty")
PAT = {"name": "Meena Rao", "age": 60, "gender": "F", "bed": "Bed 5", "diagnosis": "Observation", "history": "Healthy.",
       "baseline": {"hr": 80, "spo2": 97, "sbp": 120, "rr": 16, "temp": 37.0}, "family": {"name": "Ravi", "relation": "Son"}}
check(dock.post("/api/patients", json={**PAT, "pin": "0000"}).status_code == 403, "adding a patient at the dock needs a valid PIN")
r = dock.post("/api/patients", json={**PAT, "pin": nurse_pin})
check(r.status_code == 200 and any(p["id"] == r.json()["id"] for p in dock.get("/api/state").json()["patients"]), "nurse adds a patient at the dock")

print("Caretaker portal")
check(care.post("/api/care/login", json={"code": "AAAA-AAAA"}).status_code == 403, "bad caretaker code refused")
check(care.post("/api/care/login", json={"code": care_code.lower()}).status_code == 200, "caretaker signs in (code is case-insensitive)")
cs = care.get("/api/care/state").json()
check(cs["view"]["patient_id"] == "P2" and cs["view"]["level"] == "stable", "caretaker sees own patient, stable")
check(care.get("/api/state").status_code == 403, "caretaker cannot read whole ward")
check(c("care").get("/api/state", headers={"X-WW-As": "staff"}).status_code == 401, "caretaker cookie is not a staff cookie")
check(care.post("/api/care/presence", json={"presence": "outside"}).status_code == 200, "caretaker marks 'outside'")
r = care.post("/api/care/request", json={"kind": "update", "text": "Is she okay?"})
check(r.status_code == 200, "caretaker sends request")
rid = r.json()["id"]

print("Alert flow (SpO2 drop for P2)")
staff.post("/api/settings", json={"tick": 1, "agent_cooldown": 3})
check(staff.post("/api/patients/P2/mode", json={"mode": "spo2_drop"}).status_code == 200, "spike started")
alert = None
for _ in range(60):
    time.sleep(1)
    alert = next((a for a in staff.get("/api/state").json()["alerts"] if a["patient_id"] == "P2" and not a["resolved"]), None)
    if alert:
        break
check(alert is not None, f"AI raised an alert ({alert and alert['urgency']}, by {alert and alert['decided_by']})")
check(care.get("/api/care/state").json()["view"]["level"] in ("nurse", "doctor"), "caretaker view shows alert")
check(dock.post(f"/api/alerts/{alert['id']}/acknowledge", json={"pin": "0000"}).status_code == 403, "dock ack needs a valid PIN")
r = dock.post(f"/api/alerts/{alert['id']}/acknowledge", json={"pin": nurse_pin})
check(r.status_code == 200 and r.json()["ack_by"] == "Nurse Anjali Nair", "nurse acknowledges with PIN")
check(care.get("/api/care/state").json()["view"]["level"] == "attending", "caretaker sees 'Nurse is with patient'")
r = dock.post(f"/api/alerts/{alert['id']}/family", json={"pin": doc_pin, "message": "She is being treated, please wait outside."})
check(r.status_code == 200 and r.json()["approved_by"] == "Dr. Meera Rao", "doctor PIN approves family update")
check(any("being treated" in m["message"] for m in care.get("/api/care/state").json()["messages"]), "caretaker receives the update")
r = dock.post(f"/api/requests/{rid}/reply", json={"pin": nurse_pin, "reply": "Coming to see you now."})
check(r.status_code == 200, "nurse answers caretaker request")
check(care.get("/api/care/state").json()["requests"][0]["reply"] == "Coming to see you now.", "caretaker sees the reply")
staff.post("/api/patients/P2/mode", json={"mode": "stable"})

print("Admin")
r = staff.post("/api/admin/users", json={"name": "Test Nurse", "role": "nurse"})
check(r.status_code == 200 and r.json()["pin"], "admin adds a nurse (PIN generated)")
for bad in ("98765432101", "12345", "1234567890", "98765abcde"):
    check(staff.post("/api/patients/P4/caretakers", json={"name": "X", "phone": bad}).status_code == 400, f"phone {bad} refused")
r = staff.post("/api/patients/P4/caretakers", json={"name": "Second Visitor", "relation": "Friend", "phone": "98765 43210"})
check(r.status_code == 200 and re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}", r.json()["code"]), "issue caretaker pass")
cid, code2 = r.json()["id"], r.json()["code"]
care2 = c("care")
check(care2.post("/api/care/login", json={"code": code2}).status_code == 200, "new pass works")
check(staff.post(f"/api/caretakers/{cid}/revoke", json={}).status_code == 200, "revoke pass")
check(care2.get("/api/care/state").status_code == 401, "revoked pass signed out immediately")
ov = staff.get("/api/admin/overview").json()
check(len(ov["audit"]) > 5 and len(ov["docks"]) >= 1, "audit log and docks listed")

print("Doctor")
doc_pw = re.search(r"drmeera\s+password: (\S+)", CREDS).group(1)
doc = c("staff")
check(doc.post("/api/login", json={"username": "drmeera", "password": doc_pw}).status_code == 200, "doctor login")
check(doc.get("/admin", follow_redirects=False).status_code == 303, "doctor cannot open admin page")
check(doc.post("/api/patients/P1/mode", json={"mode": "fever"}).status_code == 403, "doctor cannot use simulator")

print("Persistence")
check(any(r["patient_id"] == "P2" for r in staff.get("/api/state").json()["runs"]), "AI runs recorded")
staff.post("/api/settings", json={"tick": 2, "agent_cooldown": 15})
check(dock.post("/api/logout").status_code == 200 and dock.get("/api/state").status_code == 401, "dock unpairs itself")
check(not next(d for d in staff.get("/api/admin/overview").json()["docks"] if d["name"] == "Ward A - Nurse Station")["paired"], "admin sees the dock as not paired")
r = staff.post("/api/admin/docks/1", json={"action": "new_code"})
check(r.status_code == 200 and c("dock").post("/api/dock/pair", json={"code": r.json()["code"]}).status_code == 200, "admin gives a new pairing code and the dock pairs again")
check(staff.post("/api/logout").status_code == 200 and staff.get("/api/state").status_code == 401, "logout ends session")

print(f"\nAll {ok} checks passed.")
