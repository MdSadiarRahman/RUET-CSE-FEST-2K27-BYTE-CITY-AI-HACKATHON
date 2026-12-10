# Night Watch — Byte City AI Hackathon (Mission 01)

Real-time fraud & risk decision engine HTTP backend built for **RUET CSE Fest 2K27 — BYTE CITY AI Hackathon (Mission 01: Night Watch)**, organised by the Department of CSE, RUET and presented by Pubali Bank PLC.

## Live Deployment & Repository Links

| Resource | URL / Value |
|---|---|
| **Public HTTPS Base URL** | https://ruet-cse-fest-2k27-byte-city-ai-hackathon-production.up.railway.app |
| **Health Check Endpoint** | [`GET /health`](https://ruet-cse-fest-2k27-byte-city-ai-hackathon-production.up.railway.app/health) → `{"status":"ok"}` (`200`) |
| **Decision Endpoint** | `POST https://ruet-cse-fest-2k27-byte-city-ai-hackathon-production.up.railway.app/decide` |
| **GitHub Repository** | https://github.com/MdSadiarRahman/RUET-CSE-FEST-2K27-BYTE-CITY-AI-HACKATHON |
| **Active Branch** | `night-watch` |

---

## How the System Works

Night Watch receives banking, security, configuration, and analyst events synchronously at `POST /decide`, enforces strict per-session sequence ordering and validation, compiles and evaluates natural-English fraud rules deterministically, updates isolated per-session account ledgers, and persists state in SQLite (WAL mode).

### Request Lifecycle (`POST /decide`)

1. **Strict Parsing & Validation (`app/validation/validator.py`):**
   - Rejects malformed JSON or non-object payloads (`400 MALFORMED_JSON`), missing fields (`400 MISSING_FIELD`), invalid types/enums/non-positive amounts or `+06:00` timestamp violations (`400 INVALID_FIELD`), and unknown event types (`400 UNKNOWN_TYPE`).
   - Rejects events for uninitialized sessions (`400 UNKNOWN_SESSION`) and unknown account IDs including `INTERNAL` transfer targets (`400 UNKNOWN_ACCOUNT`).
   - Schema validation errors never consume a sequence slot.

2. **Out-of-Order Coordination & Idempotency (`app/coordinator/coordinator.py`):**
   - Uses per-session `asyncio.Lock` isolation so concurrent nights run in parallel while events within a single session execute strictly in `seq` order.
   - Buffers out-of-order events up to the session's `gap_timeout_ms` (`1500ms`) bounded by the configured request budget (`REQUEST_TIMEOUT_S=7.5`, well inside the 8s timeout).
   - **Idempotency:** Duplicate deliveries sharing `session_id`, `seq`, and payload (ignoring differing `received_at`) return the exact original cached response (`200`). Conflicting payloads return `409 PAYLOAD_MISMATCH`; late dropped events return `409 STALE_SEQ`.

3. **Deterministic Natural-English Rule Compiler (`app/compiler/`):**
   - Compiles natural-English rulesets on `SESSION_START` and `RULES_UPDATE` into an internal AST/IR without external AI calls—guaranteeing repeatable, deterministic evaluation.
   - Evaluates nested `all` / `any` / `not` groups, strict JSON comparisons (`bool != int`), missing/type-mismatch false semantics, NFC lowercase `contains_any`, priority ordering (lower priority first, rule ID tie-breaker), and `stop` / `continue` flow control.
   - Resolves competing matched rules using **`DECLINE > HOLD > APPROVE`** precedence and emits `reason_codes` strictly from matched rules matching the winning decision.
   - Returns `422 COMPILATION_FAILED` on invalid/unparseable rule expressions.

4. **Built-in Facts & 49 Historical Features (`app/engine/facts.py`):**
   - Computes event fields, 8 built-in facts, and 49 historical `f.*` features over `seq`-ordered session history using event timestamps (`ts`, never `received_at`).
   - Returns only facts referenced by currently enabled rules.

5. **Banking Pipeline & Ledger (`app/engine/ledger.py`, `app/engine/pipeline.py`):**
   - Supports all 15 official event types (`SESSION_START`, `SESSION_END`, `RULES_UPDATE`, `TRANSFER`, `SALARY_CREDIT`, `REMITTANCE_IN`, `CARD_TXN`, `BILL_PAY`, `MFS_CASHOUT`, `LOGIN`, `SIM_SWAP`, `DEVICE_CHANGE`, `PASSWORD_RESET`, `BENEFICIARY_ADD`, `ANALYST_VERDICT`).
   - Maintains completely isolated per-session opening/available balances, debit holds, account freezes, per-Dhaka-hour `hold_capacity_per_hour`, `INTERNAL` transfers, and `ANALYST_VERDICT` capture/release + `confirmed_fraud` tracking.

6. **Persistent SQLite WAL Storage (`app/db/storage.py`):**
   - Persists sessions, accounts, holds, rulesets, events, and cached idempotency responses synchronously in SQLite WAL mode for crash/restart recovery.

---

## Project Structure

```text
night-watch/
├── app/
│   ├── main.py                     # FastAPI app factory, GET /health & POST /decide
│   ├── config.py                   # Runtime environment configuration
│   ├── schemas/
│   │   ├── events.py               # Event constants & type classifications
│   │   └── responses.py            # Response builders & strict JSON equality helpers
│   ├── validation/
│   │   └── validator.py            # Request envelope, schema, and account validation
│   ├── coordinator/
│   │   └── coordinator.py          # Per-session lock, OOO gap buffer, idempotency
│   ├── compiler/
│   │   ├── compiler.py             # Natural-English ruleset compiler entry point
│   │   ├── condition_parser.py     # Logical grouping & predicate parser
│   │   ├── outcome_parser.py       # Decision, reason, freeze & stop/continue parser
│   │   ├── keywords.py             # Official Rule Language keyword & operator tables
│   │   └── ir.py                   # Compiled rule IR & AST structures
│   ├── engine/
│   │   ├── pipeline.py             # 7-step decision pipeline & non-money handlers
│   │   ├── ledger.py               # Per-session balances, holds, freezes, verdicts
│   │   ├── facts.py                # Built-in facts & 49 historical window features
│   │   └── evaluator.py            # Deterministic rule execution & precedence engine
│   └── db/
│       └── storage.py              # SQLite WAL persistence & session hydration
├── tests/
│   ├── fixtures/Night_Watch_Night_0.json
│   ├── test_health.py
│   ├── test_validation.py
│   ├── test_compiler.py
│   ├── test_facts.py
│   ├── test_ledger.py
│   ├── test_storage.py
│   ├── test_integration.py
│   ├── test_exhaustive.py
│   └── test_night_0.py
├── Dockerfile                      # Single-worker production container (python:3.12-slim)
├── railway.toml                    # Railway Dockerfile, volume, healthcheck & 1-replica config
├── requirements.txt                # Production runtime dependencies
├── requirements-dev.txt            # Development & test dependencies
├── pyproject.toml
├── .env.example
└── README.md
```

---

## Local Setup & Run Instructions

### 1. Create Virtual Environment & Install Dependencies

```bash
git clone -b night-watch https://github.com/MdSadiarRahman/RUET-CSE-FEST-2K27-BYTE-CITY-AI-HACKATHON.git
cd RUET-CSE-FEST-2K27-BYTE-CITY-AI-HACKATHON
python -m venv .venv
```

Activate the environment:

- **Windows PowerShell:** `.\.venv\Scripts\Activate.ps1`
- **Linux/macOS:** `source .venv/bin/activate`

Install dependencies:

```bash
pip install -r requirements-dev.txt
```

### 2. Environment Variables (`.env.example`)

| Variable | Default | Description |
|---|---|---|
| `PORT` | `8080` | HTTP listen port |
| `DB_PATH` | `./data/night_watch.db` | SQLite WAL database path |
| `LOG_LEVEL` | `INFO` | Application logging level |
| `REQUEST_TIMEOUT_S` | `7.5` | Maximum request processing budget in seconds |

### 3. Start the Server Locally

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8080 --workers 1
```

Verify health:

```bash
curl http://localhost:8080/health
# {"status":"ok"}
```

### 4. Run Automated Tests (`37 tests`)

```bash
pytest -v
```

### 5. Run with Docker

```bash
docker build -t night-watch .
docker run -p 8080:8080 -e DB_PATH=/data/night_watch.db -v nightwatch_data:/data night-watch
```

---

## Production Deployment (Railway)

- **Configuration (`railway.toml`):** Uses `Dockerfile` builder, `numReplicas = 1`, `sleepApplication = false`, `healthcheckPath = "/health"`, `healthcheckTimeout = 90`, `restartPolicyType = "ON_FAILURE"`.
- **Single Worker (`--workers 1`):** Required so all concurrent requests for a session coordinate cleanly via shared in-memory buffers and per-session `asyncio.Lock`s.
- **Persistent Volume:** Mount a Railway Volume at `/data` and set environment variable `DB_PATH=/data/night_watch.db`.

---

## Tech Stack, Open-Source Libraries & Credits

- **Language & Runtime:** Python 3.12 (`python:3.12-slim`)
- **Web Framework & ASGI Server:** [FastAPI](https://fastapi.tiangolo.com/), [Uvicorn](https://www.uvicorn.org/), [Starlette](https://www.starlette.io/), [Pydantic](https://docs.pydantic.dev/)
- **Database:** SQLite (Python built-in `sqlite3` configured with `WAL` mode)
- **Testing & HTTP Client:** [Pytest](https://docs.pytest.org/), [`pytest-asyncio`](https://pytest-asyncio.readthedocs.io/), [HTTPX](https://www.python-httpx.org/)
- **Deployment & Tooling:** Docker, Railway, Git, GitHub

---

## AI Coding Assistants & Agents Used (Rulebook Disclosure)

In compliance with Byte City Rulebook §3.1, §4.1, and §6.1:

- **AI Coding Assistant / Agent:** **Google Antigravity (Gemini)** was used as an agentic AI development assistant during the preliminary window for specification analysis, system architecture planning, FastAPI/SQLite/compiler code generation and refactoring, edge-case auditing, automated `pytest` suite creation, Railway deployment configuration, and live API verification.
- **No Runtime AI/LLM Calls:** No external LLM API or generative AI model is invoked at runtime inside `GET /health` or `POST /decide`. All English rule compilation and risk evaluation run deterministically locally so identical event sequences always produce exact, reproducible competition outputs.

---

## Contributors

- **Md Sadiar Rahman**
- **Kowshik Roy**
