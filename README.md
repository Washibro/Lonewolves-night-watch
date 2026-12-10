# Night Watch — Byte City Mission 01 Fraud Decision Engine

**Team Lonewolves**

A self-contained, single-worker **FastAPI** service implementing the **Night Watch** real-time banking fraud decision API (`GET /health` and `POST /decide`), featuring:

- A 100% offline, deterministic spoken-English rule compiler
- Unicode NFC matching for Bangla (and other non-Latin) text
- Out-of-order `seq` buffering with `gap_timeout_ms`
- Idempotency caching
- Per-session concurrency locks
- An hourly hold cap
- A 7-step bank ledger

---

## Table of Contents

- [Architecture Overview](#architecture-overview)
- [Setup & Run Instructions](#setup--run-instructions)
  - [Quick Start](#quick-start)
  - [Windows (PowerShell / Command Prompt)](#windows-powershell--command-prompt)
  - [macOS (Terminal)](#macos-terminal)
- [Testing Against `Night_Watch_Night_0.json`](#testing-against-night_watch_night_0json)
- [Render Deployment Settings](#render-deployment-settings)
- [Libraries & AI Tools Disclosure](#libraries--ai-tools-disclosure)

---

## Architecture Overview

| File | Responsibility |
|------|----------------|
| `main.py` | FastAPI entry point exposing `GET /health` and `POST /decide`, run with `--workers 1` for in-memory session consistency. Parses raw JSON for strict `400 MALFORMED_JSON` responses. |
| `rule_parser.py` | Offline, deterministic English-to-JSON rule compiler supporting nested `all` / `any` / `not` boolean groups, strict JSON typing, Unicode NFC + lowercased `contains_any` (including Bangla text), unknown/fake metric isolation, and fail-closed `422 COMPILATION_FAILED` validation. |
| `features.py` | Computes only the facts a rule references: rolling-window feature calculators (`f.*`, inclusive `[t - W, t]`) and built-in facts (`account.balance`, `txn.*`, `counterparty.*`), all in Asia/Dhaka (`UTC+06:00`) time. |
| `engine.py` | Per-session state with `asyncio.Condition` locking, out-of-order `seq` buffering with `gap_timeout_ms` and `409 STALE_SEQ`, canonical payload idempotency caching (`409 PAYLOAD_MISMATCH`), the hourly hold cap, and the 7-step bank ledger. |

---

## Setup & Run Instructions

> **Important:** Always run the server with `--workers 1`. Session state is kept in memory, so multiple workers would split it.

### Quick Start

If you already have a Python environment ready:

```bash
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000 --workers 1
```

### Windows (PowerShell / Command Prompt)

```powershell
# 1. Create and activate a virtual environment
python -m venv venv
.\venv\Scripts\Activate.ps1
# (If using CMD instead of PowerShell, run: venv\Scripts\activate.bat)

# 2. Install dependencies
pip install -r requirements.txt

# 3. Start the server (MUST use --workers 1 for in-memory session state)
uvicorn main:app --host 0.0.0.0 --port 8000 --workers 1
```

> If PowerShell blocks the activation script, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, then try again.

### macOS (Terminal)

```bash
# 1. Create and activate a virtual environment
python3 -m venv venv
source venv/bin/activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Start the server (MUST use --workers 1 for in-memory session state)
uvicorn main:app --host 0.0.0.0 --port 8000 --workers 1
```

Once running, check the service:

```bash
curl http://127.0.0.1:8000/health
```

---

## Testing Against `Night_Watch_Night_0.json`

Open a second terminal (with your virtual environment activated) and run:

```bash
python test_night0.py http://127.0.0.1:8000 Night_Watch_Night_0.json
```

To verify your live Render deployment:

```bash
python test_night0.py https://your-service-name.onrender.com Night_Watch_Night_0.json
```

---

## Render Deployment Settings

| Setting | Value |
|---------|-------|
| **Build Command** | `pip install -r requirements.txt` |
| **Start Command** | `uvicorn main:app --host 0.0.0.0 --port $PORT --workers 1` |
| **Keep-Alive** | Configure a free 5-minute HTTP GET monitor on `https://your-service-name.onrender.com/health` (e.g., via [cron-job.org](https://cron-job.org)) across the grading window. |

---

## Libraries & AI Tools Disclosure

### Libraries

- **Third-party:** `fastapi`, `uvicorn`, `httpx`
- **Python Standard Library:** `asyncio`, `datetime`, `json`, `re`, `unicodedata`

### AI Assistants Used

- **Google Gemini** was used during development for specification analysis, architecture planning, parser design and rule-parser debugging, edge-case review, boilerplate code generation, and deployment verification.
- **Anthropic Claude** was used to format and proofread this README.
