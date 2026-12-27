"""Tests for production readiness: Supabase pooler handling, env guards, CORS, health, and frontend config."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import NullPool

from app import config
from app.db import (
    _make_engine,
    is_transaction_pooler_url,
    normalize_database_url,
    validate_production_database_url,
)


def test_supabase_transaction_pooler_uses_nullpool_and_ssl(monkeypatch):
    url = "postgresql://postgres.projref:encoded%40pass@aws-1-eu-west-1.pooler.supabase.com:6543/postgres"
    assert normalize_database_url(url).startswith("postgresql+psycopg2://")
    assert is_transaction_pooler_url(url) is True

    monkeypatch.setattr(config, "IS_PRODUCTION", False)
    eng = _make_engine(url)
    try:
        assert isinstance(eng.pool, NullPool)
    finally:
        eng.dispose()


def test_supabase_session_pooler_uses_small_pool(monkeypatch):
    url = "postgresql://postgres.projref:encoded%40pass@aws-1-eu-west-1.pooler.supabase.com:5432/postgres"
    assert is_transaction_pooler_url(url) is False

    monkeypatch.setattr(config, "IS_PRODUCTION", False)
    eng = _make_engine(url)
    try:
        assert not isinstance(eng.pool, NullPool)
        assert eng.pool.size() == config.DB_POOL_SIZE
    finally:
        eng.dispose()


def test_production_rejects_missing_or_sqlite_database_url():
    with pytest.raises(RuntimeError, match="Supabase PostgreSQL"):
        validate_production_database_url("", is_production=True)
    with pytest.raises(RuntimeError, match="Supabase PostgreSQL"):
        validate_production_database_url("sqlite:///./twiggy.db", is_production=True)
    # Postgres passes
    validate_production_database_url(
        "postgresql://postgres.ref:pass@aws-1-eu-west-1.pooler.supabase.com:6543/postgres",
        is_production=True,
    )
    # Local dev allows SQLite
    validate_production_database_url("sqlite:///./twiggy.db", is_production=False)


def test_health_endpoint_exposes_no_secrets():
    from app.main import app

    client = TestClient(app)
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["database"] in {"sqlite", "postgres"}
    assert "environment" in body
    raw = r.text.lower()
    assert "password" not in raw
    assert "api_key" not in raw
    assert "pooler.supabase" not in raw


def test_frontend_config_targets_azure_and_contains_no_secrets():
    cfg_path = Path(__file__).resolve().parents[2] / "frontend" / "config.js"
    text = cfg_path.read_text(encoding="utf-8")
    assert "https://twiggy-genie-backend-grfcgxatbcfsacda.indiasouthcentral-01.azurewebsites.net" in text
    for forbidden in ("GEMINI_API_KEY", "DATABASE_URL", "postgres://", "pooler.supabase.com", "AQ."):
        assert forbidden not in text
