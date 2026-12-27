"""SQLAlchemy database setup and session helpers (SQLite local, Supabase Postgres prod)."""

from __future__ import annotations

from collections.abc import Generator
from datetime import datetime, timezone
from urllib.parse import urlparse

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import NullPool

from app import config


def utcnow() -> datetime:
    """Return current UTC time as a naive datetime for consistent SQLite/Postgres storage."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


def normalize_database_url(url: str) -> str:
    """Normalize Postgres scheme so SQLAlchemy always uses psycopg2."""
    raw = (url or "").strip()
    if raw.startswith("postgres://"):
        return "postgresql+psycopg2://" + raw[len("postgres://"):]
    if raw.startswith("postgresql://"):
        return "postgresql+psycopg2://" + raw[len("postgresql://"):]
    return raw


def is_transaction_pooler_url(url: str) -> bool:
    """Return True when the URL targets Supabase/PgBouncer Transaction Pooler (port 6543)."""
    parsed = urlparse(normalize_database_url(url))
    return parsed.port == 6543


def _is_local_host(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in {"localhost", "127.0.0.1", "::1"}


def validate_production_database_url(url: str, *, is_production: bool, allow_sqlite: bool = False) -> None:
    """Fail fast in production if DATABASE_URL is missing or accidentally points to SQLite."""
    if not is_production or allow_sqlite:
        return
    norm = normalize_database_url(url)
    if not norm or norm.startswith("sqlite"):
        raise RuntimeError(
            "ENVIRONMENT=production requires DATABASE_URL to point to Supabase PostgreSQL "
            "(not empty or SQLite). Set DATABASE_URL in Azure App Service environment variables."
        )


def _make_engine(url: str):
    validate_production_database_url(
        url,
        is_production=config.IS_PRODUCTION,
        allow_sqlite=config.ALLOW_SQLITE_IN_PROD,
    )
    norm_url = normalize_database_url(url)
    if norm_url.startswith("sqlite"):
        eng = create_engine(
            norm_url,
            connect_args={"check_same_thread": False},
            future=True,
            pool_pre_ping=True,
        )

        @event.listens_for(eng, "connect")
        def _set_sqlite_pragma(dbapi_connection, connection_record):  # noqa: ARG001
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        return eng

    connect_args: dict[str, str] = {}
    if "sslmode=" not in norm_url and not _is_local_host(norm_url) and config.DB_SSLMODE:
        connect_args["sslmode"] = config.DB_SSLMODE

    # Supabase Transaction Pooler (PgBouncer port 6543): use NullPool so SQLAlchemy
    # does not hold client-side pooled sessions across transactions.
    # psycopg2 uses unnamed statements by default, avoiding prepared-statement collisions.
    if is_transaction_pooler_url(norm_url):
        return create_engine(
            norm_url,
            connect_args=connect_args,
            future=True,
            poolclass=NullPool,
        )

    # Session Pooler (port 5432) or direct Postgres: small pool with pre-ping + recycle.
    return create_engine(
        norm_url,
        connect_args=connect_args,
        future=True,
        pool_pre_ping=True,
        pool_size=config.DB_POOL_SIZE,
        max_overflow=config.DB_MAX_OVERFLOW,
        pool_recycle=config.DB_POOL_RECYCLE,
    )


engine = _make_engine(config.DATABASE_URL)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def init_db() -> None:
    """Create all database tables if they do not exist (never drops or erases data)."""
    from app import models  # noqa: F401

    Base.metadata.create_all(bind=engine)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
