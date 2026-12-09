# Setting up WardWatch on a new laptop

Follow these steps once. After that, starting WardWatch is one double-click.

## Windows

### 1. Install the tools (one time)

1. **Python 3.10 or newer** – https://www.python.org/downloads/
   During install, tick **"Add python.exe to PATH"**.
2. **Ollama** – https://ollama.com/download
   Install it and open the Ollama app once (a llama icon appears near the clock).
3. **Git** – https://git-scm.com/download/win (default options are fine).
4. **GitHub CLI** (optional, makes sign-in easy) – https://cli.github.com

### 2. Get the code

Open **PowerShell** and run:

```powershell
cd $HOME\Documents
gh auth login            # sign in to the GitHub account that owns the repo (choose GitHub.com, HTTPS, browser)
gh repo clone <github-username>/WardWatch
cd WardWatch
```

(Without the GitHub CLI: `git clone https://github.com/<github-username>/WardWatch.git` and sign in when asked.)

### 3. Set up (one time, about 5–20 minutes)

Double-click **`setup.bat`** in the WardWatch folder. It:

1. creates a Python virtual environment in `.venv`,
2. installs the libraries from `requirements.txt`,
3. downloads the IBM Granite model (`ollama pull granite4.1:3b`, about 2 GB).

### 4. Start WardWatch

Double-click **`run.bat`**. A black window opens and the browser opens **http://127.0.0.1:8000** after a few
seconds. The very first start takes about a minute while ChromaDB downloads its embedding model.

Keep the black window open while using WardWatch; close it to stop.

## macOS / Linux

```bash
# install Python 3.10+, Ollama (https://ollama.com/download) and Git first
cd ~/Documents
gh repo clone <github-username>/WardWatch     # or: git clone https://github.com/<github-username>/WardWatch.git
cd WardWatch
chmod +x setup.sh run.sh
./setup.sh        # one time
./run.sh          # every time
```

On a Mac the virtual environment is created in `~/wardwatch-venv` (outside iCloud-synced folders, which can break it).

## First start: your sign-in details

The first time WardWatch starts it creates its database (`data/wardwatch.db`) and prints, and saves to
`data/credentials.txt`:

- the **admin** username and password (sign in at `/login`),
- a **doctor** login and PIN,
- two **nurse PINs** and a **pairing code** for the first nurse dock (open `/dock` on the nurse-station screen),
- one **caretaker code** per patient (family members open `/care`).

Keep that file private. Add or change staff, docks and caretaker passes later in **Admin**. To start over with new
credentials, stop WardWatch and delete `data/wardwatch.db*` (this also deletes all history).

## Opening it on phones (caretaker portal)

Start with `WARDWATCH_HOST=0.0.0.0 ./run.sh` (Windows: `set WARDWATCH_HOST=0.0.0.0` then `run.bat`) and open
`http://<laptop-IP>:8000/care` on a phone on the same Wi-Fi. On a Mac, find the IP with `ipconfig getifaddr en0`.

## Checking it works

- Top bar shows a green **AI online** chip → Granite is being used.
  An amber **AI offline** chip means Ollama is not running or the model is not downloaded: open the Ollama app,
  or run `ollama pull granite4.1:3b`. WardWatch still works with its backup rules.
- Top bar shows green **Live** → the page is receiving live readings.

## Getting the latest changes

```powershell
cd $HOME\Documents\WardWatch
git pull
```

Then run `setup.bat` again only if `requirements.txt` changed.

## Common problems

| Problem | Fix |
|---|---|
| `'python' is not recognized` | Reinstall Python and tick "Add python.exe to PATH", then open a new window. |
| Port 8000 already in use | Close the other WardWatch window, or start with `set WARDWATCH_PORT=8080` then `run.bat`. |
| Amber "AI offline" chip | Open the Ollama app; check `ollama list` shows `granite4.1:3b`. |
| First answer from Granite is slow | Normal: the model is loading into memory. Later answers are faster. |
| Want to show it on a phone on the same Wi-Fi | `set WARDWATCH_HOST=0.0.0.0` before `run.bat`, then open `http://<laptop-IP>:8000`. |
