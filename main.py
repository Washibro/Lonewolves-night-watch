import json
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from engine import NightWatchEngine

app = FastAPI(title="Night Watch Fraud Engine", version="1.0.0")
engine = NightWatchEngine()


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        body = json.loads(raw.decode("utf-8"))
    except Exception:
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    status_code, payload = await engine.handle_event(body)
    return JSONResponse(status_code=status_code, content=payload)