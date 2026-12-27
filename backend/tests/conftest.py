"""Shared pytest setup ensuring an isolated, initialized, and seeded SQLite DB in every run.

Why this fixture exists instead of wrapping every TestClient in `with TestClient(app) as client:`:
- In MCP Python SDK v2 (`mcp==2.4.1`), `mcp.session_manager.run()` can only be called ONCE
  per `MCPServer` instance in a process.
- Entering `TestClient(app)` lifespan in multiple tests causes `test_mcp_server.py` to fail
  with `RuntimeError: StreamableHTTPSessionManager .run() can only be called once per instance.`
- Initializing and seeding the database once at session start guarantees tests pass in ANY
  order and on completely clean CI runners where `twiggy.db` does not exist yet, while leaving
  production lifespan behaviour untouched.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

_TEMP_DB_DIR: tempfile.TemporaryDirectory[str] | None = None


def pytest_configure(config) -> None:  # noqa: ARG001
    """Point tests at a fresh temporary SQLite file when DATABASE_URL is not explicitly set."""
    global _TEMP_DB_DIR
    if not os.environ.get("DATABASE_URL"):
        _TEMP_DB_DIR = tempfile.TemporaryDirectory(prefix="twiggy_pytest_")
        db_path = Path(_TEMP_DB_DIR.name) / "test_twiggy.db"
        os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"


def pytest_unconfigure(config) -> None:  # noqa: ARG001
    """Remove temporary test SQLite database after pytest finishes."""
    global _TEMP_DB_DIR
    if _TEMP_DB_DIR is not None:
        try:
            _TEMP_DB_DIR.cleanup()
        except OSError:
            pass
        _TEMP_DB_DIR = None


@pytest.fixture(scope="session", autouse=True)
def init_and_seed_test_db() -> None:
    """Create all tables and seed restaurants/dishes once per pytest session."""
    from app.db import SessionLocal, init_db
    from app.models import Restaurant
    from app.seed import seed_database

    init_db()
    with SessionLocal() as db:
        if db.query(Restaurant).count() == 0:
            seed_database(db)
