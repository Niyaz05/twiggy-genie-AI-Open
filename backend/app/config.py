"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

# backend/ — parent of this package. Repo root is one level above that.
BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
# Keep the historical name used by callers that resolve paths from the backend root.
BASE_DIR = BACKEND_DIR

# Prefer backend/.env. Fall back to a repo-root .env so existing local setups keep working.
if (BACKEND_DIR / ".env").exists():
    load_dotenv(BACKEND_DIR / ".env")
elif (REPO_ROOT / ".env").exists():
    load_dotenv(REPO_ROOT / ".env")


def _resolve_data_dir(raw: str) -> Path:
    path = Path(raw)
    if path.is_absolute():
        return path
    return (BACKEND_DIR / path).resolve()


def _default_data_dir() -> Path:
    env_dir = os.getenv("DATA_DIR")
    if env_dir:
        return _resolve_data_dir(env_dir)
    for candidate in (BACKEND_DIR / "data", REPO_ROOT / "data"):
        if (candidate / "restaurants.json").exists():
            return candidate
    bundled = BACKEND_DIR / "twiggy_genie_v1"
    if (bundled / "restaurants.json").exists():
        return bundled
    return REPO_ROOT / "twiggy_genie_v1"


def _resolve_database_url(url: str) -> str:
    """Anchor relative SQLite paths to backend/ so they do not depend on the process cwd."""
    if not url.startswith("sqlite:") or ":memory:" in url:
        return url
    prefix = "sqlite:///"
    if not url.startswith(prefix):
        return url
    path_part = url[len(prefix):]
    if path_part.startswith("/"):
        return url
    absolute = (BACKEND_DIR / path_part).resolve()
    return prefix + str(absolute)


def _bool_env(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


ENVIRONMENT: str = os.getenv("ENVIRONMENT", "development").strip().lower() or "development"
IS_PRODUCTION: bool = ENVIRONMENT in {"production", "prod"}
ALLOW_SQLITE_IN_PROD: bool = _bool_env("ALLOW_SQLITE_IN_PROD", False)
AUTO_SEED_CATALOG: bool = _bool_env("AUTO_SEED_CATALOG", True)

_RAW_DATABASE_URL: str = os.getenv("DATABASE_URL", "").strip()
DATABASE_URL: str = _resolve_database_url(
    _RAW_DATABASE_URL or f"sqlite:///{BACKEND_DIR / 'twiggy.db'}"
)
DB_POOL_SIZE: int = int(os.getenv("DB_POOL_SIZE", "3"))
DB_MAX_OVERFLOW: int = int(os.getenv("DB_MAX_OVERFLOW", "2"))
DB_POOL_RECYCLE: int = int(os.getenv("DB_POOL_RECYCLE", "300"))
DB_SSLMODE: str = os.getenv("DB_SSLMODE", "require").strip()

DATA_DIR: Path = _default_data_dir()

DELIVERY_SPEED_KMH: float = float(os.getenv("DELIVERY_SPEED_KMH", "20"))
CHECK_OPEN_HOURS: bool = _bool_env("CHECK_OPEN_HOURS", False)
HIGH_VALUE_THRESHOLD: float = float(os.getenv("HIGH_VALUE_THRESHOLD", "2000"))
CONFIRM_TTL_SECONDS: int = int(os.getenv("CONFIRM_TTL_SECONDS", "300"))

STATUS_ACCEPTED_AFTER_SECONDS: int = int(os.getenv("STATUS_ACCEPTED_AFTER_SECONDS", "10"))
STATUS_PREPARING_AFTER_SECONDS: int = int(os.getenv("STATUS_PREPARING_AFTER_SECONDS", "60"))
STATUS_OUT_FOR_DELIVERY_AFTER_SECONDS: int = int(os.getenv("STATUS_OUT_FOR_DELIVERY_AFTER_SECONDS", "180"))
STATUS_DELIVERED_AFTER_SECONDS: int = int(os.getenv("STATUS_DELIVERED_AFTER_SECONDS", "360"))

GEMINI_API_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"

# Primary LLM defaults to Google Gemini via its OpenAI-compatible endpoint.
# Explicit LLM_BASE_URL / LLM_API_KEY / LLM_MODEL override these (e.g. for local Ollama).
LLM_BASE_URL: str = os.getenv("LLM_BASE_URL", "").strip() or GEMINI_API_BASE_URL
LLM_API_KEY: str = os.getenv("LLM_API_KEY", "").strip() or GEMINI_API_KEY
LLM_MODEL: str = os.getenv("LLM_MODEL", "").strip() or GEMINI_MODEL

FALLBACK_BASE_URL: str = os.getenv("FALLBACK_BASE_URL", "").strip()
FALLBACK_API_KEY: str = os.getenv("FALLBACK_API_KEY", "").strip()
FALLBACK_MODEL: str = os.getenv("FALLBACK_MODEL", "").strip()

LLM_INPUT_COST_PER_1M: float = float(os.getenv("LLM_INPUT_COST_PER_1M", "0.0"))
LLM_OUTPUT_COST_PER_1M: float = float(os.getenv("LLM_OUTPUT_COST_PER_1M", "0.0"))

# Empty means derive from incoming request host/port (e.g. http://127.0.0.1:8000/mcp locally).
MCP_SERVER_URL: str = os.getenv("MCP_SERVER_URL", "").strip()

# Optional comma-separated hosts for MCP DNS-rebinding protection (e.g. my-app.azurewebsites.net).
# When unset, DNS-rebinding host rejection is disabled so Azure/proxy hostnames are accepted.
MCP_ALLOWED_HOSTS: list[str] = [
    h.strip()
    for h in os.getenv("MCP_ALLOWED_HOSTS", "").split(",")
    if h.strip()
]

# Rate limit for POST /api/eval/token (per IP per window; comfortable headroom for ~50 test calls)
EVAL_TOKEN_RATE_LIMIT: int = int(os.getenv("EVAL_TOKEN_RATE_LIMIT", "120"))
EVAL_TOKEN_WINDOW_SECONDS: int = int(os.getenv("EVAL_TOKEN_WINDOW_SECONDS", "60"))

# Comma-separated browser origins allowed to call the API when the UI is hosted separately.
# Trailing slashes are stripped automatically because browsers send Origin without one.
# "*" is the default for local dev; set the exact Vercel origin in production.
CORS_ORIGINS: list[str] = [
    origin.strip().rstrip("/")
    for origin in os.getenv("CORS_ORIGINS", "*").split(",")
    if origin.strip()
]

# Default city centre coordinates for eval users and signup defaults
CITY_CENTRES: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
