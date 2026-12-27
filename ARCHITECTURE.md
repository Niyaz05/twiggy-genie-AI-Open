# Twiggy Genie — Architecture

A single-process FastAPI + SQLAlchemy backend (Azure App Service, Linux, Python 3.12, 1 instance, 1 worker) paired with a plain HTML/CSS/JS frontend (Vercel) and Supabase Postgres (SQLite locally).

```mermaid
flowchart TD
    User["User Browser\n(Vercel: frontend/index.html + config.js)"] -->|REST + SSE /api/chat + /api/orders/:id/stream| API["FastAPI Backend\n(Azure App Service: backend/app/main.py)"]
    Inspector["MCP Inspector / Automated Evals"] -->|Streamable HTTP + Bearer /mcp| MCP["MCPServer v2\n(backend/app/mcp_server.py)"]
    API -->|POST /api/eval/token (rate limited)| Rate["Per-IP Rate Limiter"]
    API -->|Chat turn + Stop cancel_event| Genie["Genie Tool Loop\n(backend/app/genie.py, max 8 steps)"]
    Genie -->|httpx2 + ClientSession + Bearer| MCP
    Genie --> LLM["OpenAI-compatible LLM Client\n(backend/app/llm.py)\nPrimary + Fallback + Backoff"]
    API --> Svc["Shared Service Layer\n(backend/app/service.py)"]
    MCP --> Svc
    API -->|REST only| FB["Feedback Table\n(comments never sent to LLM)"]
    Svc --> DB[("SQLAlchemy\nSupabase Postgres (prod, SSL + small pool)\nSQLite (local & tests)")]
    FB --> DB
```

## Components

- **Database (`backend/app/db.py`, `backend/app/models.py`, `backend/app/seed.py`)**
  - SQLite for local dev/tests; **Supabase PostgreSQL** in production. When `ENVIRONMENT=production`, startup fails fast if `DATABASE_URL` is missing or points to SQLite.
  - Transaction Pooler (port `6543`) automatically uses `NullPool` + `psycopg2` (unnamed statements, no prepared-statement collisions) + `sslmode=require`. Session Pooler (port `5432`) uses a small pool (`pool_size=3`, `max_overflow=2`, `pool_recycle=300`, `pool_pre_ping=True`).
  - Idempotent upsert seed preserves `R001`–`R120` and `D0001`–`D3000` (catalog only — never creates test users or fake orders, never wipes data).
  - Passwords hashed with `scrypt` + random salt; bearer tokens hashed with `SHA-256`.
  - `Restaurant.description` stays internal in DB — never serialized to REST, MCP, or LLM.

- **Service Layer (`backend/app/service.py`, `backend/app/schemas.py`)**
  - Single source of truth for REST and MCP.
  - ETA = `prep_minutes + (haversine_km / DELIVERY_SPEED_KMH) * 60` (default 20 km/h).
  - Enforced in code at add, preview, and place:
    - Diet (`veg`, `jain`, `eggetarian`, `nonveg`) and allergen checks.
    - Closed restaurants (`is_open=false`) rejected; `open_hours` gated behind `CHECK_OPEN_HOURS=false`.
    - Request price limit (`max_total`) is a hard cap; profile `budget` warns only.
    - Single-use `OrderConfirmation` tied to `user_id` and exact cart SHA-256 hash, expiring after 5 minutes.
    - Totals above ₹2000 require a second `preview_order(confirm_high_value=true)`.
    - Order status timeline (`PLACED`, `ACCEPTED`, `PREPARING`, `OUT_FOR_DELIVERY`, `DELIVERED`, or `CANCELLED`) derived from elapsed time; cancel allowed only in `PLACED`/`ACCEPTED`.
    - `"Your usual"` aggregates past non-cancelled orders and re-validates every dish against current diet, allergens, and open status.
    - All carts, orders, and feedback are strictly filtered by `user_id`. No tool can change delivery address.

- **MCP Server (`backend/app/mcp_server.py`)**
  - Official `mcp` Python SDK v2 (`MCPServer`, `streamable_http_app`, `TokenVerifier`) — no `fastmcp`.
  - Mounted at `/mcp` with `mcp.session_manager.run()` in FastAPI's `lifespan`.
  - Host/origin security (`TransportSecuritySettings`) accepts Azure hostnames by default and supports an explicit `MCP_ALLOWED_HOSTS` allowlist.

- **Genie Chat (`backend/app/genie.py`, `backend/app/llm.py`)**
  - Custom max-8-step loop (no agent framework) calling `/mcp` with the user's bearer token.
  - Validates tool names and arguments via JSON Schema; returns errors to the model to retry; counts invalid tool calls and fallback use.
  - Negation-safe restriction extractor ignores statements like `"I'm not allergic to peanuts"`; enforces non-negated restrictions and surfaces them to the user.
  - Code-level confirmation gate: `place_order` requires user "yes" after a shown preview (and a second yes above ₹2000).
  - Stop/disconnect cancels before `place_order` dispatch and shields in-flight `place_order` so no half-placed order can occur.
  - Streams tool status labels, structured `preview` cards, `order_receipt` cards, live cart updates, and tokens over SSE.
  - Strips reasoning tags and ignores `reasoning_content`.

- **Optional Location Flow & Privacy (`backend/app/service.py`, `backend/app/main.py`, `frontend/index.html`)**
  - Browser Geolocation API is called **only** when the user clicks **Use my location** (never on page load). `PERMISSION_DENIED`, `POSITION_UNAVAILABLE`, and `TIMEOUT` fall back cleanly to the city-centre default.
  - REST-only endpoints (`POST /api/profile/location`, `DELETE /api/profile/location`), scoped strictly to the authenticated user. No MCP tool can read or modify coordinates or delivery address.
  - Coordinates are rounded to 3 decimal places (~110 m). Nearest dataset city is computed via haversine distance to actual `Restaurant` coordinates in the DB (no external maps API).
  - Locations >30 km from every dataset restaurant return `out_of_range` and change nothing.
  - If the nearest city differs from the user's current city, the API returns `needs_city_switch_confirmation` first; only with `confirm_city_switch=true` does it switch city, clear the cart, and cancel pending confirmations. Any coordinate or city change cancels pending `OrderConfirmation` rows and clears in-memory chat confirmation state while keeping the text `delivery_address` unchanged.
  - Privacy: user and restaurant `lat`/`lng` are never included in Genie's system prompt, REST catalog responses, or any MCP tool output.

- **Feedback (`backend/app/models.py`, `backend/scripts/summarize_feedback.py`)**
  - Single `feedback` table via REST only (`/api/feedback`): thumbs up/down + optional comment on chat replies, 1–5 stars on `DELIVERED` orders only (user-scoped). Comments never enter any LLM prompt.

- **Evals (`backend/evals/run_mcp.py`, `backend/evals/run.py`)**
  - `run_mcp.py`: no-LLM scripted checks against `/mcp` (local or live deployed URL).
  - `run.py`: runs all `intents.json` entries through Genie, fails loudly on unknown `expect` keys, checks tool calls + DB state, separates no-match-in-city intents, supports `--resume` and `--delay`, and writes `evals/RESULTS.md`.

- **Frontend Config (`frontend/config.js`)**
  - Pure static HTML/CSS/JS deployed on Vercel (no build step, no `VITE_*` env injection). Automatically selects same-origin `""` on `localhost:8000`/`127.0.0.1:8000`, `http://127.0.0.1:8000` on other local ports, and `https://twiggy-genie-backend-grfcgxatbcfsacda.indiasouthcentral-01.azurewebsites.net` in production.

- **Deployment**
  - Manual Azure CLI zip deploy (`az webapp deploy`) to existing App Service `twiggy-genie-backend` in `twiggy-genie-rg` (Linux, Python 3.12, Basic B1, India South Central). GitHub Actions workflow removed.

- **Testing & CI Isolation (`backend/tests/conftest.py`)**
  - In CI, no pre-existing `twiggy.db` file is checked into git. A session-scoped autouse fixture points pytest at a fresh temporary SQLite database (unless `DATABASE_URL` is explicitly set), calls `init_db()`, and seeds restaurants/dishes once before tests run.
  - Because MCP SDK v2's `StreamableHTTPSessionManager.run()` can only be called once per `MCPServer` instance in a process, test modules using `TestClient(app)` rely on `conftest.py` for DB setup instead of repeatedly entering FastAPI's `lifespan`, while `test_mcp_server.py` starts the full lifespan once over uvicorn.
