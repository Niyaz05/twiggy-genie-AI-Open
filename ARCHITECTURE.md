# Twiggy Genie — Architecture

A single-process FastAPI + SQLAlchemy monolith with one shared service layer powering both REST endpoints and the official MCP Python SDK (v2) server.

```mermaid
flowchart LR
    UI["frontend/ index.html + config.js"] -->|REST + SSE /api/chat| API["FastAPI (backend/app/main.py)"]
    Inspector["MCP Inspector / External Client"] -->|Streamable HTTP + Bearer /mcp| MCP["MCPServer v2 (backend/app/mcp_server.py)"]
    API --> Genie["Genie Tool Loop (backend/app/genie.py, max 8 steps)"]
    Genie -->|httpx2 + ClientSession + Bearer| MCP
    Genie --> LLM["OpenAI-compatible Client (backend/app/llm.py)\nPrimary + Fallback + Backoff"]
    API --> Svc["Service Layer (backend/app/service.py)"]
    MCP --> Svc
    Svc --> DB[("SQLAlchemy\nSQLite / Postgres")]
```

## Key Components

- **Database (`backend/app/db.py`, `backend/app/models.py`, `backend/app/seed.py`)**
  - SQLite by default (`DATABASE_URL` switches to Postgres).
  - Original IDs preserved (`R001`–`R120`, `D0001`–`D3000`).
  - Passwords hashed with `scrypt` + random salt; bearer tokens hashed with `SHA-256`.
  - `Restaurant.description` is stored in the DB but **never** serialized in any schema, returned by any tool, or sent to the LLM.

- **Service Layer (`backend/app/service.py`, `backend/app/schemas.py`)**
  - Single source of truth used by both REST and MCP.
  - ETA = `prep_minutes + (haversine_km / DELIVERY_SPEED_KMH) * 60` (default 20 km/h).
  - Enforced in code (independent of any prompt):
    - Diet (`veg`, `jain`, `eggetarian`, `nonveg`) and allergen checks at `add_to_cart`, `preview_order`, and `place_order`.
    - Closed restaurants (`is_open=false`) rejected; `open_hours` check behind `CHECK_OPEN_HOURS` (default `false`).
    - Hard `max_total` cap blocks; profile `budget` warns only.
    - Single-use `OrderConfirmation` tied to `user_id` and exact cart SHA-256 hash, expiring after 5 minutes.
    - Orders above ₹2000 require `confirm_high_value=true` on a second `preview_order` before a confirmation ID is issued.
    - All cart/order queries filtered by `user_id`; no tool can modify `delivery_address`.
    - Order status derived from elapsed time since `placed_at`; cancel allowed only in `PLACED` or `ACCEPTED`.

- **MCP Server (`backend/app/mcp_server.py`)**
  - Built on official `mcp` Python SDK v2 (`MCPServer`, `streamable_http_app`, `TokenVerifier`).
  - Mounted into FastAPI at `/` so its Streamable HTTP endpoint lives at `/mcp`, with `mcp.session_manager.run()` wired into FastAPI's `lifespan`.
  - Exposes 8 tools with typed Pydantic input and output schemas.

- **Genie Chat (`backend/app/genie.py`, `backend/app/llm.py`)**
  - Custom max-8-step loop (no agent framework) connected to `/mcp` with the logged-in user's bearer token.
  - Validates every tool name and argument against JSON Schema before invoking MCP; errors are returned to the model to retry.
  - Deterministically extracts and saves dietary/allergen restrictions mentioned in chat via `service.add_user_restrictions`.
  - Enforces confirmation gating in code: `place_order` is blocked until the user says yes after seeing a ready preview (and a second yes above ₹2000).
  - Strips reasoning blocks (`<think>`, `<thought>`, `<|channel>thought...<channel|>`) and ignores `reasoning_content`.
  - Streams tool calls, live cart updates, and assistant tokens to the browser over SSE.
