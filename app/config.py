from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    """Runtime configuration loaded from environment variables."""

    port: int = int(os.getenv("PORT", "8080"))
    db_path: str = os.getenv("DB_PATH", "./data/night_watch.db")
    log_level: str = os.getenv("LOG_LEVEL", "INFO")
    request_budget_s: float = float(os.getenv("REQUEST_TIMEOUT_S", "7.5"))

    def ensure_db_dir(self) -> None:
        """Create parent directory for SQLite database if needed."""
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)


settings = Settings()
