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

## Open-Source Libraries & AI Tools Used
- **Open-Source Libraries:** FastAPI, Uvicorn, Starlette, Pydantic, HTTPX, Pytest, pytest-asyncio
- **AI Coding Assistants:** Google Antigravity (Gemini)
