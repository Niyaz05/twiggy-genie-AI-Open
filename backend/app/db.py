"""SQLAlchemy database setup and session helpers (SQLite local, Supabase Postgres prod)."""

from __future__ import annotations

from collections.abc import Generator
from datetime import datetime, timezone
from urllib.parse import urlparse

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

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


def _is_local_host(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in {"localhost", "127.0.0.1", "::1"}


def _make_engine(url: str):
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

    # Supabase Postgres (session pooler): small pool + SSL required + pre-ping + recycle
    connect_args: dict[str, str] = {}
    if "sslmode=" not in norm_url and not _is_local_host(norm_url) and config.DB_SSLMODE:
        connect_args["sslmode"] = config.DB_SSLMODE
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
