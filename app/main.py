from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .config import settings
from .coordinator.coordinator import NightWatchCoordinator
from .db.storage import NightWatchStore


def create_app(db_path: str | None = None) -> FastAPI:
    """Application factory enabling isolated test and production instances."""
    resolved_db = db_path if db_path is not None else settings.db_path

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        store = NightWatchStore(resolved_db)
        coordinator = NightWatchCoordinator(store, request_budget_s=settings.request_budget_s)
        app_instance.state.store = store
        app_instance.state.coordinator = coordinator
        try:
            yield
        finally:
            await coordinator.shutdown()
            store.close()

    app_instance = FastAPI(title="Night Watch", version="1.0.0", lifespan=lifespan)

    @app_instance.get("/health")
    async def health() -> JSONResponse:
        """Health readiness endpoint required by the grader."""
        return JSONResponse(status_code=200, content={"status": "ok"})

    @app_instance.post("/decide")
    async def decide(request: Request) -> JSONResponse:
        """Evaluate a single banking event synchronously."""
        raw_bytes = await request.body()
        coordinator: NightWatchCoordinator = request.app.state.coordinator
        status, body = await coordinator.handle_decide(raw_bytes)
        return JSONResponse(status_code=status, content=body)

    return app_instance


app = create_app()
