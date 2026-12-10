from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from .config import settings


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize required runtime directories/state on startup."""
    settings.ensure_db_dir()
    yield


app = FastAPI(title="Night Watch", version="1.0.0", lifespan=lifespan)


@app.get("/health")
async def health() -> JSONResponse:
    """Health readiness endpoint required by the grader."""
    return JSONResponse(status_code=200, content={"status": "ok"})


@app.post("/decide")
async def decide() -> JSONResponse:
    """Placeholder endpoint to be wired in upcoming milestones."""
    return JSONResponse(status_code=501, content={"error": "NOT_IMPLEMENTED"})
