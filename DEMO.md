# WardWatch: demo guide

## Before the demo (10 minutes)

1. Make sure the **Ollama** app is running (llama icon in the menu bar).
2. Start WardWatch so phones on the same Wi-Fi can reach it:
   ```bash
   cd ~/WardWatch
   WARDWATCH_HOST=0.0.0.0 ./run.sh
   ```
3. Open `data/credentials.txt` (created on the first start). It has the admin password, doctor login, nurse PINs,
   the dock pairing code and one caretaker code per patient. Keep it off the projector.
4. Set up three screens (one browser is fine; each kind of sign-in has its own cookie):
   - **Window A: Admin / doctor**: `http://127.0.0.1:8000/login` → sign in as `admin` → open **Simulator**.
     Open **Dashboard** in a second tab.
   - **Window B: Nurse dock**: `http://127.0.0.1:8000/dock` → enter the pairing code → click
     **🔇 Tap to enable alarm sound** → **Check in / out** → Nurse Anjali's PIN. Click **Full screen**.
   - **Phone: Caretaker**: on the phone open **`http://Sakshis-MacBook-Air.local:8000/care`** (the same on every
     Wi-Fi; type the `http://`). If the phone can't open `.local` names (some Android phones), use the IP address the
     terminal prints at start-up and enter Lakshmi's (P2) caretaker code → **Turn on alerts** → **Waiting outside the ward**.
     If the college Wi-Fi blocks phone-to-laptop traffic, connect the laptop to the phone's hotspot, or use a narrow
     browser window instead of the phone.
5. In the Simulator set every patient to **Normal**.

Pairing codes and caretaker codes are single-use per device. To demo again, create a new code in **Admin → Nurse docks**
(**New pairing code**) or **Admin → Caretaker passes** (**Issue pass**).

## Demo script (about 6 minutes)

1. **The problem** (welcome page `/`): caretakers are kept outside critical care; nurses are stretched; alarms are
   ignored; families don't know what's happening.
2. **Three ways in** (welcome page cards): staff password, a shared nurse dock with PINs (no phones at the bedside,
   no logging out every shift), and a caretaker access code on a printed pass.
3. **Context-aware AI** (Dashboard): Ramesh (Bed 1, COPD) shows SpO₂ 90% in red but is only **Watching**. The AI
   note says 90% is normal for him, so neither the nurse nor his son is disturbed.
4. **Emergency** (Simulator): press **SpO₂ drop** for **Lakshmi (Bed 2)**. Within a few seconds:
   - **Dock**: red flashing banner and alarm: "Bed 2 Lakshmi Devi (HIGH)".
   - **Phone**: full-screen red alert with sound and vibration: "Lakshmi needs attention: nurse and doctor alerted.
     Please stay near the ward entrance."
   - **Dashboard**: alert card with the reason, what to do first, who was notified and the evidence the AI used.
5. **Explain the AI** (AI Agent tab): the 4 graph steps, the patient-record and guideline passages ChromaDB found,
   and IBM Granite's raw JSON answer, running on this laptop.
6. **Nurse responds** (Dock): **Acknowledge** → PIN pad → Anjali's PIN. The alarm stops; the phone changes to
   "Nurse Anjali Nair is with Lakshmi".
7. **Talk to the family** (Dock): **Update family…** → edit → **Approve & send** → PIN. The message appears on the phone.
8. **Caretaker asks** (Phone): tap **Please give me an update**. It pops up in the dock's *Caretaker requests* →
   type a reply → **Reply** → PIN → the phone shows the reply.
9. **Escalation** (Simulator): press **Fever** for **Priya (Bed 4)** and leave it. If Granite says MEDIUM and nobody
   acknowledges within 60 s, the alert **escalates to the doctor**. (Granite may judge it HIGH straight away, which
   alerts the doctor at once.)
10. **Safety & accountability** (Admin): staff accounts and PINs, dock pairing, caretaker passes, **Discharge**,
    and the **audit log** showing who did what and when.
11. Reset: press **Normal** for every patient in the Simulator.

## Tech stack (one line each)

- **Python + FastAPI + Uvicorn**: web server, REST API, WebSockets for live updates.
- **SQLite**: database in one file on this computer (`data/wardwatch.db`).
- **LangGraph**: the AI agent's 4-step workflow.
- **ChromaDB**: vector database for retrieval (RAG) over patient records and guidelines.
- **IBM Granite 4.1 3B via Ollama**: the language model, running locally.
- **HTML / CSS / JavaScript**: pages, SVG charts, Web Audio alarm, Vibration and Notification APIs.

## How it works (30-second version)

Simulated monitors produce 5 vital signs for each bed every 2 seconds. Readings are saved to SQLite and streamed to
the screens. An abnormal reading starts the AI agent: it looks up the patient's record and guidelines in ChromaDB,
asks Granite what the reading means for this patient, then safety rules can only raise the urgency. MEDIUM alerts the
nurse dock, HIGH also alerts the doctor, and the caretaker gets a plain-language alert at the same moment. Everything
anyone does is signed (password or PIN) and audit-logged.

## Likely questions

| Question | Answer |
|---|---|
| Why not just use threshold alarms? | They ignore who the patient is and cause alarm fatigue. The AI keeps watching when a value is normal *for this patient* and explains its decisions. |
| Do you need the 3B model? Will it run on a normal PC? | It's what makes the decisions patient-specific. 3B is ~2 GB and answers in about 0.5 s on our laptop (Apple M4, 16 GB). Any laptop with 8 GB RAM can run it. Without it, backup rules and safety rules still alert. |
| What if the AI is wrong? | Safety rules always force HIGH for dangerous values; the AI can only add judgement, never silence a dangerous reading. Staff stay in charge. |
| Why a dock instead of nurse phones? | Phones are not kept at the bedside, and nurses change shifts. The dock stays signed in; each nurse checks in with a PIN and signs every action, so it is fast and accountable. |
| What if no nurse is checked in? | Alerts go straight to the doctor and the dock shows a warning. |
| Can a caretaker see other patients or medical details? | No. The server only gives a caretaker their own patient's plain-language status and messages. The pass can be revoked, and it stops working on discharge. |
| Can someone guess a code? | Caretaker codes are 8 characters (~850 billion combinations) and wrong attempts are rate-limited; PINs are checked per dock with limits; everything is hashed and audit-logged. |
| Where is the data? | In SQLite on the hospital's computer. Nothing goes to the cloud. |
| What about real monitors? | Replace the simulator with an HL7 FHIR / device feed. The rest of the pipeline stays the same. |
| Future work? | SMS / WhatsApp alerts in Kannada and other languages, an installable app with background notifications, EHR integration, clinical validation. |

## If something goes wrong

| Problem | Fix |
|---|---|
| Top bar says "AI offline" | Open the Ollama app; `ollama list` should show `granite4.1:3b`. Demo still works with backup rules. |
| Dock asks for a pairing code again | Admin → **Pair a nurse dock** → **New pairing code** → enter the new code. |
| Phone can't open the page | Same Wi-Fi? Started with `WARDWATCH_HOST=0.0.0.0`? Try the laptop's hotspot. |
| No alarm sound | Tap the sound button on the dock / **Turn on alerts** on the phone (browsers need one tap first). |
| Forgot the admin password | Stop the server, delete `data/wardwatch.db*`, start again: new credentials are generated (this also clears history). |
