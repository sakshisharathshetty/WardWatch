# WardWatch

**An agentic AI system for continuous patient vitals monitoring and context-aware clinical alerts.**

Community / Societal Project · Department of Computer Science & Engineering
Sahyadri College of Engineering & Management, Mangaluru · 2026–27

| Team member | USN |
|---|---|
| Savi J Poonja A | 4SF25CS179 |
| Jiya Shetty | 4SF25CS095 |
| Sakshi S Shetty | 4SF25CS169 |
| Saniha Shetty | 4SF25CS175 |

Guide: **Mr. Srinivas**, Assistant Professor, Dept. of CSE

> **Quick start (Windows):** double-click `setup.bat` once, then `run.bat`. Full steps for a new laptop: [SETUP.md](SETUP.md).

---

## 1. The problem

In general hospital wards, especially in understaffed public hospitals, vital signs are checked by hand every few
hours. Warning signs that appear between checks are missed. Bedside monitors that do exist raise alarms on fixed
thresholds that ignore who the patient is, so staff get too many alarms that need no action and start ignoring them
(alarm fatigue).

## 2. The idea

WardWatch watches every patient's vital signs continuously. When a reading looks abnormal, an **AI agent**:

1. looks up **that patient's own medical records** and the **relevant clinical guidelines** (Retrieval-Augmented Generation),
2. asks an **IBM Granite** language model, running **locally** through Ollama, what the reading means *for this patient*,
3. decides what to do: **keep watching**, **alert the nurse**, or **alert the nurse and doctor**, and drafts an
   update for the **family** that is sent only after a staff member approves it.

The same reading can lead to different decisions. An SpO₂ of 90% is the normal baseline for a COPD patient, so
WardWatch keeps watching; the same 90% in a patient on morphine after surgery is an emergency.

All data stays on the local computer. No cloud AI is used.

## 3. Objectives

1. Monitor patient vital signs in real time and show patient status, trends and alerts on a live dashboard.
2. Use an AI agent with RAG and a locally hosted IBM Granite model to judge each abnormal reading against the
   patient's history and clinical guidelines, and send tiered alerts to nurses and doctors and staff-approved updates
   to families, keeping all patient data on the hospital's own computer.

---

## 4. Tech stack

| Part | Technology |
|---|---|
| Language | Python 3.10+ |
| Web server | FastAPI + Uvicorn |
| Live updates | WebSockets |
| AI agent | LangGraph |
| Vector database (RAG) | ChromaDB (built-in all-MiniLM-L6-v2 embeddings) |
| Language model | IBM Granite 4.1 (3B) via Ollama, model name `granite4.1:3b` |
| Frontend | HTML, CSS, JavaScript (no framework); charts drawn as plain SVG |

---

## 5. Project structure

```
WardWatch/
├── app.py              # FastAPI server: monitoring loop, alerts, escalation, API, WebSocket
├── agent.py            # LangGraph agent: check_vitals -> retrieve_context -> reason -> decide
├── knowledge.py        # ChromaDB knowledge base: patient records + guidelines, search()
├── simulator.py        # Simulated bedside monitors: baseline, deterioration, spikes
├── requirements.txt
├── setup.bat / run.bat # one-click setup and start (Windows)
├── setup.sh  / run.sh  # the same for macOS / Linux
├── SETUP.md            # step-by-step guide for a new laptop
├── data/
│   ├── patients.json           # fictional patients
│   └── guidelines/*.md         # short clinical guideline texts
└── static/
    ├── common.css / common.js  # shared top bar, live connection, charts, alert cards
    ├── index.html              # Home
    ├── dashboard.html          # Dashboard
    ├── patient.html            # Patient detail page
    ├── simulator.html          # Simulator
    ├── agent.html              # AI Agent
    └── admin.html              # Admin
```

---

## 6. How it works

```
 Simulator (vitals every 2 s)
        │
        ▼
  check_vitals ──(all normal)──► END (no AI call)
        │ abnormal
        ▼
  retrieve_context ──► ChromaDB: 2 patient-record passages + 3 guideline passages
        ▼
  reason ──────────► IBM Granite (Ollama) returns JSON {urgency, reason, action}
        │              (if Ollama is down: backup rules)
        ▼
  decide ──────────► safety rules, then:
                      LOW    → keep watching (no alert)
                      MEDIUM → alert Nurse (escalates to Doctor if not acknowledged in 60 s)
                      HIGH   → alert Nurse + Doctor
                      + family update drafted, sent only after staff approval
```

### 6.1 Simulator (`simulator.py`)

- Each patient has a **baseline** for 5 vitals: heart rate (`hr`), SpO₂ (`spo2`), systolic BP (`sbp`),
  breathing rate (`rr`), temperature (`temp`).
- Every tick, each vital moves a fraction of the way towards a **target** plus small random noise
  (noise: hr ±1.5, spo2 ±0.4, sbp ±2, rr ±0.5, temp ±0.05).
- **Modes** per patient: `stable` (target = baseline, speed 0.12), `deteriorating` (target = the patient's
  `deteriorates_to` values, speed 0.06) or a **spike** (speed 0.35):

| Spike | Target values |
|---|---|
| SpO₂ drop | SpO₂ 84, RR 9, HR 104 |
| Fast heart rate | HR 134 |
| Low blood pressure | SBP 82, HR 116 |
| Fever | Temp 39.4, HR 112, RR 24 |
| Slow breathing | RR 7, SpO₂ 88 |

### 6.2 Knowledge base (`knowledge.py`)

- ChromaDB, in memory, rebuilt at start-up. Two collections:
  - `patient_records`: one passage per paragraph of each patient's history, with metadata `patient_id`.
  - `guidelines`: one passage per `## section` of each Markdown file in `data/guidelines/`.
- `search(patient_id, question)` returns the top 2 records for that patient and the top 3 guideline passages,
  each with its source and a similarity score.
- New patients added from the Admin tab are added to ChromaDB immediately.

### 6.3 Agent (`agent.py`, LangGraph)

State: `patient`, `vitals`, `findings`, `context`, `decision`, `trace` (each step appends
`{step, ms, note}` so the AI Agent tab can show what happened).

1. **check_vitals** compares with the **screening ranges** (editable on Admin): HR 50–100, SpO₂ 94–100,
   SBP 100–200, RR 10–22, Temp 36.0–38.0. If nothing is outside these ranges, the graph ends.
2. **retrieve_context**: query = diagnosis + findings → `knowledge.search()`.
3. **reason** sends the patient, vitals, findings and retrieved passages to Granite with `format="json"`,
   temperature 0.1, and gets back `{"urgency": "low|medium|high", "reason": "...", "action": "..."}`.
   **Backup rules** if Ollama fails: a finding counts only if it is also far from the patient's baseline
   (tolerance hr 10, spo2 2, sbp 12, rr 3, temp 0.6). None → low, one → medium, two or more → high.
4. **decide**: **safety rules** always force HIGH: SpO₂ < 85, RR < 8 or > 30, SBP < 90, HR > 130,
   temp > 39.5. Then notify: low → nobody, medium → Nurse, high → Nurse + Doctor.

Every decision records who made it: **IBM Granite**, **Backup rules**, or "+ Safety rules" when they raised it.

### 6.4 Server (`app.py`)

- **Monitoring loop**: every tick (default 2 s), steps each patient, stores the last 120 readings, broadcasts
  them over the WebSocket, and runs the agent for abnormal readings. The agent re-checks the same patient at
  most every 15 s and runs in a background thread so monitoring never waits.
- **Alerts**: one open alert per patient. If a later run gives a higher urgency, the alert is **upgraded** in place.
  An alert is **resolved** automatically once the patient's vitals have been back in range for 3 readings.
- **Escalation loop**: a MEDIUM alert not acknowledged within 60 s is escalated to the Doctor.
- **Family update**: each alert has a drafted message; staff can edit it and it is recorded as sent only after
  **Approve & send**.
- Everything is kept in memory.

#### API

| Method | Path | Purpose |
|---|---|---|
| GET | `/`, `/dashboard`, `/patient`, `/simulator`, `/agent`, `/admin` | Pages |
| GET | `/api/state` | Patients, history, status, alerts, family updates, agent runs, settings, model status, guidelines |
| POST | `/api/patients/{id}/mode` | `{"mode": "stable" / "deteriorating" / spo2_drop / fast_hr / low_bp / fever / slow_breathing}` |
| POST | `/api/patients/{id}/check` | Run the agent on the latest reading now |
| POST | `/api/patients` | Add a patient (name, age, gender, bed, diagnosis, history, baseline, family) |
| POST | `/api/settings` | `running`, `tick`, `agent_cooldown`, `escalate_after`, `model`, `screen` ranges |
| POST | `/api/search` | `{"question", "patient_id"}` → ChromaDB passages |
| POST | `/api/alerts/{id}/acknowledge` | Acknowledge an alert |
| POST | `/api/alerts/{id}/family` | `{"message"}`, approve and send the family update |
| WS | `/ws` | Live events: `vitals`, `status`, `mode`, `alert`, `family`, `agent_run`, `patients`, `settings`, `model` |

---

## 7. The website

Shared top bar: **WardWatch** logo, tabs, AI model status (green "AI: granite4.1:3b" or amber "Using rules"),
live connection status, light/dark switch, clock.

| Tab | Contents |
|---|---|
| **Home** | Project title and problem, live counts, the 4-step "How it works", the COPD vs morphine example, 6 feature cards, tech stack, team and guide. |
| **Dashboard** | A card per bed: name, age, diagnosis, 5 vital tiles (red if outside range), SpO₂ and heart-rate trends, status pill (Stable / Watching / Alert), NEWS2 score, the AI's note. Right side: alert cards and family updates. Clicking a card opens the patient page. |
| **Patient page** | Details, medical record (as stored in ChromaDB), 5 large graphs with the normal range shaded green and the baseline dashed, spike buttons, "Run AI check now", this patient's alerts and recent AI decisions. |
| **Simulator** | Pause/resume, sliders for reading interval, AI re-check interval and escalation time, buttons per patient, live readings table. |
| **AI Agent** | The 4 graph steps light up for the selected run; list of runs; run details (reading, findings, decision, who decided, passages with similarity, prompt, Granite's raw answer); "Run agent now"; "Ask the knowledge base". |
| **Admin** | Edit screening ranges, change the Ollama model, add a patient (stored in ChromaDB), view the guideline files. |

---

## 8. Data

Fictional patients in `data/patients.json`:

| ID | Name | Age | Diagnosis | Baseline (HR, SpO₂, SBP, RR, Temp) | Deteriorates to | Family |
|---|---|---|---|---|---|---|
| P1 | Ramesh Kumar | 68 M | COPD flare-up, usual SpO₂ 88–92% | 84, 90, 132, 20, 37.0 | SpO₂ 84, RR 28, HR 112 | Suresh Kumar (Son) |
| P2 | Lakshmi Devi | 45 F | Day 1 after appendix surgery, on morphine pump | 78, 98, 118, 15, 37.1 | SpO₂ 85, RR 7, HR 108 | Ravi Shankar (Husband) |
| P3 | Abdul Rahman | 72 M | Heart failure, on beta-blocker and diuretic | 72, 96, 124, 17, 36.8 | SBP 84, HR 118, SpO₂ 93 | Fatima Rahman (Daughter) |
| P4 | Priya Shetty | 30 F | Pneumonia, on IV antibiotics | 88, 96, 114, 18, 37.6 | Temp 39.2, HR 124, SBP 94, RR 26 | Anita Shetty (Mother) |

Guidelines (`data/guidelines/`, simplified summaries): `news2_escalation.md`, `low_oxygen.md`,
`opioid_breathing.md`, `heart_rate_bp.md`, `fever_sepsis.md`.

---

## 9. How to run

You need **Python 3.10+** and **[Ollama](https://ollama.com/download)**. See [SETUP.md](SETUP.md) for every step.

**Windows:** `setup.bat` (once) → `run.bat`.
**macOS / Linux:** `chmod +x *.sh && ./setup.sh` (once) → `./run.sh`.

Manual:

```bash
ollama pull granite4.1:3b
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Open **http://127.0.0.1:8000**. The first start takes about a minute while ChromaDB downloads its embedding model.
If Ollama is not running, WardWatch still works with the backup rules and says so.

Other options: `WARDWATCH_MODEL=granite4.1:8b` (another model), `WARDWATCH_HOST=0.0.0.0` (open it from other
devices on the same Wi-Fi), `WARDWATCH_PORT=8080`.

## 10. Demo script (3 minutes)

1. **Home**: explain the problem and the 4 steps.
2. **Dashboard**: Ramesh (Bed 1, COPD) shows SpO₂ 90% in red but is only **Watching**; the AI says it is his normal.
3. **Simulator**: press **SpO₂ drop** for Lakshmi (Bed 2).
4. **AI Agent**: the graph lights up step by step; open the run to show the retrieved passages and Granite's answer.
5. **Dashboard**: Lakshmi's HIGH alert (why, what to do first, nurse + doctor). **Update family…** → **Approve & send**, then **Acknowledge**.
6. **Simulator**: press **Fever** for Priya (Bed 4) and leave the MEDIUM alert; after 60 s it **escalates to the doctor**.
7. Open a patient page to show the full graphs, then press **Normal** to reset.

## 11. Safety by design

- **Safety rules always win** over the AI for dangerous values.
- **Never silent**: if the AI is unavailable, the backup rules still raise alerts.
- **Explainable**: every alert shows its reason, the passages it used and who decided.
- **Human in the loop**: staff acknowledge alerts and approve every family message.
- **Private**: the model runs locally; nothing is sent to the cloud.

## 12. Limitations and future scope

Prototype for demonstration only: simulated vitals, fictional patients, simplified guidelines, in-memory data,
no login, family messages shown on screen rather than sent. **Not a medical device; not for real patients.**

Future work: real bedside monitors and wearables (HL7 FHIR), hospital EHR integration, SMS/WhatsApp family updates
in regional languages, persistent storage and user accounts, full NEWS2 (with consciousness and oxygen use), and
clinical validation with doctors and nurses.

## 13. SDGs

- **SDG 3 – Good Health and Well-Being**: earlier detection of deterioration.
- **SDG 9 – Industry, Innovation and Infrastructure**: low-cost AI health infrastructure on ordinary computers.
- **SDG 10 – Reduced Inequalities**: affordable for public and rural hospitals; no paid cloud services.
