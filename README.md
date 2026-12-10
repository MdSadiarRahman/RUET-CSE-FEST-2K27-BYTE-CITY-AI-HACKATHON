# Night Watch — Byte City AI Hackathon (Mission 01)

Real-time fraud rule engine HTTP service for **Byte City Bank** (RUET CSE Fest 2K27).

## Tech Stack
- **Language:** Python 3.12+
- **Web Framework:** FastAPI + Uvicorn (single async worker)
- **Persistence:** SQLite (WAL mode) with in-memory session state
- **Testing:** Pytest + HTTPX
- **Containerization:** Docker

## Endpoints
- `GET /health` → Returns `{"status": "ok"}` (HTTP 200)
- `POST /decide` → Synchronously evaluates banking events and returns decisions

## Architecture Overview
- **Validation Layer (`app/validation/`):** Strict JSON parsing and schema/type/enum checks before touching sequence state (`400` errors never consume a `seq` turn).
- **Ordering & Idempotency Coordinator (`app/coordinator/`):** Per-session `asyncio` locking, `gap_timeout_ms` (`1500ms`) out-of-order buffer, exact duplicate replay, `409 PAYLOAD_MISMATCH`, and `409 STALE_SEQ`.
- **Deterministic Rule Compiler (`app/compiler/`):** Compiles natural-English fraud rules (Rule Language §1.7 & §2) into deterministic ASTs, returning `422 COMPILATION_FAILED` only on unparseable rules while treating out-of-table concepts as missing.
- **Fact & Feature Engine (`app/engine/facts.py`):** Evaluates `event.*` fields, all 8 built-in facts, and all 49 historical `f.*` features over `seq`-ordered session history using `ts`.
- **Banking Ledger & Pipeline (`app/engine/ledger.py`, `app/engine/pipeline.py`):** Implements the 7-step money-out pipeline, analyst hold capacity per Dhaka hour, account freezes, `INTERNAL` credits, and `ANALYST_VERDICT` hold resolution + `confirmed_fraud` tracking.
- **Persistence (`app/db/storage.py`):** Hybrid in-memory state backed synchronously by SQLite WAL transactions for crash/restart durability.

## Local Setup

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# Linux/macOS:
# source .venv/bin/activate

pip install -r requirements-dev.txt
uvicorn app.main:app --host 0.0.0.0 --port 8080
```

## Run Tests

```bash
pytest -v
```

## Docker Run

```bash
docker build -t night-watch .
docker run -p 8080:8080 night-watch
```

## Production Deployment (Railway)
- **Branch:** `night-watch` (`railway.toml` pins `Dockerfile` build, `numReplicas = 1`, `sleepApplication = false`, and `/health` healthcheck).
- **Single Worker:** Uvicorn runs with `--workers 1` so all concurrent requests share the in-memory out-of-order coordinator and per-session locks.
- **Persistent Storage:** Mount a Railway Volume at `/data` and set:
  - `DB_PATH=/data/night_watch.db`
  - `REQUEST_TIMEOUT_S=7.5`
  - `LOG_LEVEL=INFO`
  - (`PORT` is injected automatically by Railway.)

## Open-Source Libraries & AI Tools Used
- **Open-Source Libraries:** FastAPI, Uvicorn, Starlette, Pydantic, HTTPX, Pytest, pytest-asyncio
- **AI Coding Assistants:** Google Antigravity (Gemini)
