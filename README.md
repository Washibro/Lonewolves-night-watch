# Night Watch - Team Lonewolves

## Architecture
- main.py: FastAPI service (/health, /decide) running with --workers 1 for in-memory session consistency.
- rule_parser.py: Offline deterministic rule compiler with nested boolean groups, Unicode NFC Bangla matching, and 422 fail-closed validation.
- features.py: Computes referenced facts over Asia/Dhaka (+06:00) time windows.
- engine.py: Per-session state, out-of-order seq buffering, idempotency caching (409), hourly hold cap, and 7-step bank ledger.

## Run Locally
    pip install -r requirements.txt
    uvicorn main:app --host 0.0.0.0 --port 8000 --workers 1

## AI Assistants Disclosure
- Built with assistance from Google Gemini for architecture planning, rule-parser debugging, and deployment verification.
