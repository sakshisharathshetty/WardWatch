# WardWatch

**Continuous patient monitoring with a local AI agent that alerts the nurse, the doctor and the patient's caretaker
waiting outside the ward.**

Community / Societal Project · Department of Computer Science & Engineering
Sahyadri College of Engineering & Management, Mangaluru · 2026–27

| Team member | USN |
|---|---|
| Savi J Poonja A | 4SF25CS179 |
| Jiya Shetty | 4SF25CS095 |
| Sakshi S Shetty | 4SF25CS169 |
| Saniha Shetty | 4SF25CS175 |

Guide: **Mr. Srinivas**, Assistant Professor, Dept. of CSE

> **Quick start:** macOS `./setup.sh` once, then `./run.sh` · Windows `setup.bat` once, then `run.bat`.
> First start prints the admin password, nurse PINs, dock pairing code and caretaker codes, and saves them in
> `data/credentials.txt`. Full steps: [SETUP.md](SETUP.md) · Demo script and Q&A: [DEMO.md](DEMO.md) ·
> Code map: [docs/CODE_GRAPH.md](docs/CODE_GRAPH.md).

---

## 1. The problem

Hospitals do not allow a patient's caretaker into the intensive care unit or the wards. The caretaker waits outside,
with no idea how the patient is doing, while nurses look after many beds and check vital signs only every few hours.
Warning signs between checks are missed, bedside monitors raise so many fixed-threshold alarms that staff start
ignoring them, and the family only hears something when a staff member has time to come out.

## 2. The solution

WardWatch watches every patient's vital signs continuously. When a reading looks abnormal, an **AI agent** reads that
patient's own record and clinical guidelines, decides what the reading means **for this patient**, and alerts the
right people at the same moment:

| Who | Where | How they get in | What they get |
|---|---|---|---|
| **Nurse** | **Nurse dock**: a shared screen at the nurse station | Dock is paired once by the admin and stays signed in. Each nurse **checks in/out of a shift with a personal PIN** and confirms every action with it. No phones, no logging out. | Flashing banner and alarm sound until acknowledged, bed overview, trends, caretaker requests, caretaker passes; can add a new nurse (confirmed with their own PIN) |
| **Doctor** | Own phone or laptop | Username + password (and a PIN for use at a dock) | Dashboard, AI reasoning and evidence, HIGH alerts and escalations |
| **Caretaker** | Own phone, outside the ward | **Access code** printed on a caretaker pass issued by the nurse | Plain-language status, a full-screen alert with sound and vibration, staff-approved messages, "Call the nurse", "I'm waiting outside" |
| **Admin** | Laptop | Username + password | Staff accounts and PINs, dock pairing, caretaker passes, discharge, thresholds, AI model, audit log, simulator |

The same reading can lead to different decisions. SpO₂ 90% is normal for a COPD patient, so WardWatch keeps watching
(and does not scare the family); the same 90% after surgery on morphine is an emergency.

## 3. Tech stack

| Part | Technology |
|---|---|
| Language | Python 3.10+ |
| Web server | FastAPI + Uvicorn (async) |
| Live updates | WebSockets, filtered per role |
| Database | **SQLite** (`data/wardwatch.db`, Python standard library, WAL mode) |
| Security | PBKDF2-SHA256 password hashing, HMAC-SHA256 lookups for PINs / codes / session tokens, HttpOnly SameSite cookies, rate limits on every sign-in, audit log |
| AI agent | LangGraph (4-step state graph) |
| Retrieval (RAG) | ChromaDB with built-in all-MiniLM-L6-v2 embeddings |
| Language model | IBM Granite 4.1 **3B** via Ollama (`granite4.1:3b`), on the same computer |
| Frontend | HTML, CSS, JavaScript (no framework); charts as plain SVG; Web Audio alarm; Vibration and Notification APIs |

No cloud services. All patient data and the AI model stay on the hospital's own computer.

## 4. Project structure

```
WardWatch/
├── app.py              # server: monitoring loop, agent runs, alerts, escalation, all API routes, WebSocket
├── auth.py             # sign-in for staff / dock / caretaker, sessions, PINs, codes, rate limits, first-run seed
├── db.py               # SQLite schema and helpers (users, sessions, docks, shifts, patients, codes, alerts, ...)
├── agent.py            # LangGraph agent: check_vitals -> retrieve_context -> reason (Granite) -> decide
├── knowledge.py        # ChromaDB knowledge base: patient records + guidelines
├── simulator.py        # simulated bedside monitors
├── data/patients.json  # 4 fictional patients (loaded into the database on first start)
├── data/guidelines/    # short clinical guideline texts used by the AI
├── static/             # pages: welcome, login, dock, care, overview, dashboard, patient, simulator, agent, admin
├── tests/smoke_test.py # 42 end-to-end checks against a running server
├── tools/code_graph.py # regenerates docs/CODE_GRAPH.md
└── docs/CODE_GRAPH.md  # map of modules, functions, routes and pages
```

## 5. How it works

```
Simulator (vitals every 2 s) ──► SQLite (24 h history)
        │
  check_vitals ──(all in range)──► END
        │ abnormal
  retrieve_context ──► ChromaDB: patient record + guideline passages
  reason ────────────► IBM Granite 3B (Ollama) → {urgency, reason, action}   (backup rules if Ollama is down)
  decide ────────────► safety rules can only raise urgency
        │
  LOW    → keep watching, nobody is disturbed
  MEDIUM → nurse dock alarm (doctor too if no nurse is checked in; escalates to doctor after 60 s)
  HIGH   → nurse dock + doctor
  MEDIUM/HIGH → caretaker portal: "needs attention, nurse/doctor alerted, please stay near the entrance"
  Nurse acknowledges with PIN → caretaker sees "Nurse Anjali is with Priya"
  Staff approve a message → caretaker receives it · Caretaker taps "Call the nurse" → dock inbox
  Vitals back in range for 3 readings → alert resolved → caretaker sees "stable"
```

Details of the simulator, the agent and the knowledge base are in the module docstrings and
[docs/CODE_GRAPH.md](docs/CODE_GRAPH.md).

### Access rules (enforced on the server)

- Every API route declares the roles allowed (`need(...)` in `app.py`); pages for staff redirect to `/login`.
- Each kind of access has its own cookie (`ww_staff`, `ww_dock`, `ww_care`), so one laptop can show all three during
  a demo; the page tells the server which one to use.
- A caretaker can only ever see **their own patient's** plain-language status, messages and requests. No vital signs,
  no other patients. Revoking a pass or discharging the patient signs them out instantly.
- Dock pairing codes are 6 digits, single use, valid 15 minutes. Caretaker codes are 8 characters (31⁸ ≈ 850 billion).
  Sign-in attempts are rate-limited per device; PIN attempts per dock.
- Passwords, PINs, codes and session tokens are stored only as hashes. Every sign-in, alert, acknowledgement,
  message, pass and setting change is written to the audit log with who did it.

## 6. Do we need the 3B model?

The AI is what makes WardWatch more than a threshold alarm: it reads the patient's history and decides that SpO₂ 90%
is fine for the COPD patient but an emergency for the post-surgery patient, and explains why. IBM Granite 4.1 **3B**
is small enough (~2 GB) to run on an ordinary laptop: on the development Mac (Apple M4, 16 GB) it answers in about
0.5 s. Larger models are slower without being needed for a one-sentence judgement. WardWatch still works without the
model: backup rules compare against the patient's baseline, and the safety rules always apply.

## 7. How to run

You need **Python 3.10+** and **[Ollama](https://ollama.com/download)**. See [SETUP.md](SETUP.md).

```bash
./setup.sh      # once: virtual environment, libraries, ollama pull granite4.1:3b
./run.sh        # every time; opens http://127.0.0.1:8000
```

Options: `WARDWATCH_HOST=0.0.0.0` (open from phones on the same Wi-Fi), `WARDWATCH_PORT=8080`,
`WARDWATCH_MODEL=granite4.1:8b`, `WARDWATCH_DB=/path/to.db`, `WARDWATCH_ADMIN_PASSWORD=...` (first start only).

Tests: start a server on a throwaway database, then `python tests/smoke_test.py http://127.0.0.1:8000`.

## 8. Safety by design

- **Safety rules always win** over the AI for dangerous values; **never silent**: backup rules if the AI is down.
- **No nurse checked in?** Alerts go straight to the doctor, and the dock shows a warning.
- **Explainable**: every alert shows its reason, the passages used and who decided (AI / rules).
- **Human in the loop**: staff acknowledge alerts and approve every detailed message to the family; the automatic
  caretaker alert contains no clinical details.
- **Accountable**: every action at the shared dock is signed with a personal PIN and audit-logged.
- **Private**: model and database run locally.

## 9. Limitations and future scope

Prototype: simulated vitals, fictional patients, simplified guidelines. **Not a medical device; not for real
patients.** Phone alerts need the caretaker page to be open (browsers allow sound only after a tap; notifications
need HTTPS when not on localhost).

Future: real bedside monitors (HL7 FHIR), SMS / WhatsApp alerts in regional languages, installable app with
background push notifications, hospital EHR integration, multiple wards, clinical validation.

## 10. SDGs

- **SDG 3 – Good Health and Well-Being**: earlier detection of deterioration, families kept informed.
- **SDG 9 – Industry, Innovation and Infrastructure**: low-cost AI on ordinary computers.
- **SDG 10 – Reduced Inequalities**: affordable for public and rural hospitals; no paid cloud services.
