# Twiggy Genie

Food-ordering system with a shared SQLAlchemy service layer, an official MCP Python SDK v2 (`MCPServer`) server at `/mcp`, a custom max-8-step Genie tool loop (no agent framework), and a plain HTML/CSS/JS frontend.

- **`backend/`** — FastAPI, SQLAlchemy, MCP server, dataset, scripts, evals, tests. Deployed on **Azure App Service** (Linux, Python 3.12, 1 instance, 1 worker).
- **`frontend/`** — plain HTML, CSS, and JavaScript. Deployed on **Vercel**.
- **Database** — **Supabase Postgres** (session pooler, SSL, small pool) in production; **SQLite** for local dev and tests.
- **LLM** — Google Gemini via its OpenAI-compatible endpoint (`GEMINI_API_KEY`, `GEMINI_MODEL=gemini-2.5-flash`). Optional `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` override (e.g. local Ollama) and optional `FALLBACK_*`. Frontend never receives the API key.
- **Requirements & cost doc** — see [SRD.md](SRD.md) (features, limits, verified tool pricing, and 3 cost scenarios).

## Repository Layout

```
.github/workflows/deploy-azure.yml   # Tests + deploys backend/ to Azure App Service
frontend/
  index.html                         # Plain HTML/CSS/JS UI (cards, SSE tracking, feedback, usuals)
  config.js                          # Public API origin (empty = same origin locally)
  vercel.json
backend/
  app/                               # FastAPI, service layer, MCP v2 server, Genie loop, models
  evals/                             # run_mcp.py (no LLM), run.py (full intent eval -> RESULTS.md)
  scripts/                           # check_tool_calling.py, summarize_feedback.py
  tests/                             # pytest suite
  twiggy_genie_v1/                   # restaurants.json, dishes.json, intents.json
  requirements.txt
  pytest.ini
  .env.example
```

## 1. Local Setup

```bash
# From repo root
uv venv --python python3.12 .venv
uv pip install --python .venv/bin/python -r backend/requirements.txt

cp backend/.env.example backend/.env

# Seed SQLite (idempotent — safe to run twice; never erases users or orders)
cd backend
../.venv/bin/python -m app.seed
```

Run the app locally:

```bash
cd backend
../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

- UI: `http://127.0.0.1:8000/` (served from `../frontend` automatically)
- Health: `http://127.0.0.1:8000/health`
- MCP (Streamable HTTP, Bearer auth): `http://127.0.0.1:8000/mcp`
- Swagger docs: `http://127.0.0.1:8000/docs`

- Live SSE order tracking timeline (`GET /api/orders/{order_id}/stream`), `"Your usual"` reorders (`GET /api/orders/usual`), and REST-only feedback (`POST/GET /api/feedback`).
- **Optional location ("Use my location")**: calls the browser Geolocation API only on button click (never on page load) to refine delivery ETA estimates. Handles denied, unavailable, and timeout errors by keeping the city-centre default. Rounds coordinates to 3 decimals (~110 m), picks the nearest dataset city from its restaurant coordinates (no paid maps API), rejects locations >30 km from all cities without changing anything, asks before switching city (clearing the cart and cancelling any pending confirmation), cancels pending confirmations on any location/city change, lets users remove saved coordinates (`DELETE /api/profile/location`), keeps the text delivery address unchanged, and never sends coordinates to the LLM or returns them from MCP tools.

All REST endpoints, `/mcp`, and `evals/run_mcp.py` work **without any LLM**.

## 2. Getting a Test Token & MCP Inspector

```bash
curl -s -X POST http://127.0.0.1:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Returns `{"token":"tg_..."}`. Rate-limited per IP (default `120` requests per `60s`, configurable via `EVAL_TOKEN_RATE_LIMIT` / `EVAL_TOKEN_WINDOW_SECONDS`).

Connect MCP Inspector:
1. `npx @modelcontextprotocol/inspector`
2. Transport: **Streamable HTTP**
3. URL: `http://127.0.0.1:8000/mcp` (or `https://<your-app>.azurewebsites.net/mcp`)
4. Header: `Authorization: Bearer <your_token>`

Tools (typed input + output schemas, no address-change tool):
`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`.

## 3. Tests, Feedback Summary & Evals

```bash
cd backend

# Pytest suite (27 tests; uses isolated temp SQLite DB via tests/conftest.py)
../.venv/bin/python -m pytest -v

# No-LLM scripted MCP eval (local or pass --base-url https://<your-app>.azurewebsites.net)
../.venv/bin/python evals/run_mcp.py

# Tool-calling smoke check on configured LLM
../.venv/bin/python scripts/check_tool_calling.py

# Full intent eval (resumable, respects rate limits, fails on unknown expect keys, writes RESULTS.md)
../.venv/bin/python evals/run.py --delay 1.5
../.venv/bin/python evals/run.py --resume --delay 1.5

# Feedback counts and average delivered-order rating
../.venv/bin/python scripts/summarize_feedback.py
```

Verified local checks (real numbers):
- `pytest -v`: **27/27 passed** (diet/allergen blocking, negated restriction safety, optional location permission fallback/far-away/city-switch/isolation/privacy, Supabase URL normalization, seed preserving users/orders, usuals rules, feedback rules/isolation/summary, `/api/eval/token` 50+ call rate limit, unknown `expect` key failure, confirmation lifecycle, >₹2000 rule, injection exclusion, live MCP v2 flow).
- `evals/run_mcp.py`: **11/11 passed** (includes `Host: *.azurewebsites.net` header acceptance).
- `evals/run.py` against a live LLM: run after setting `GEMINI_API_KEY` and `GEMINI_MODEL` in `backend/.env` — real results will be written to `backend/evals/RESULTS.md` with date, model, commit, metrics, and failed intents. *(Note: during verification on 2026-12-27, Google's API returned HTTP 404 stating `models/gemini-2.5-flash` is no longer available to new users and recommending `gemini-3.5-flash-lite`; `GEMINI_MODEL` remains `gemini-2.5-flash` pending explicit approval to switch.)*

## 4. Click-by-Click Deployment

### A. Supabase (Postgres database only)
1. Go to [supabase.com](https://supabase.com), sign in, and click **New project**.
2. Choose a name, a strong database password (save it), and the closest region (e.g. `ap-south-1` Mumbai). Wait for provisioning.
3. Click **Connect** (top bar) → select **Session pooler** (port `5432`, IPv4-compatible).
4. Copy the URI and ensure it uses `postgresql+psycopg2://` and `?sslmode=require`:
   ```
   postgresql+psycopg2://postgres.<project-ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres?sslmode=require
   ```
5. Auth stays inside Twiggy Genie (`scrypt` password hashes + `SHA-256` token hashes). Do **not** enable Supabase Auth.

### B. Azure App Service (Azure for Students — Linux, Python 3.12, 1 instance, 1 worker)
1. Open the [Azure Portal](https://portal.azure.com) → **Create a resource** → **Web App**.
2. Choose your **Azure for Students** subscription and a resource group.
3. Enter a globally unique app name (e.g. `twiggy-genie-api`), **Publish: Code**, **Runtime stack: Python 3.12**, **Operating System: Linux**, closest region, **Pricing plan: Free F1** (or Basic B1 — 1 instance).
4. Click **Review + create** → **Create**.
5. After creation, open the Web App → **Settings → Configuration → General settings**:
   - **Startup Command:** `python -m uvicorn app.main:app --host 0.0.0.0 --port 8000`
   - Click **Save**.
6. Open **Settings → Environment variables** and add:
   - `DATABASE_URL` = your Supabase Session pooler URI (with `?sslmode=require`) — **required in production** so the app does not fall back to local SQLite
   - `DB_POOL_SIZE` = `3`
   - `DB_MAX_OVERFLOW` = `2`
   - `CORS_ORIGINS` = `https://<your-vercel-domain>` (no trailing slash; update after Step C)
   - `GEMINI_API_KEY` = your Gemini API key (Azure App Service Application Setting — **never** commit to git or workflow YAML)
   - `GEMINI_MODEL` = `gemini-2.5-flash` (or an approved active free-tier model such as `gemini-3.5-flash-lite` if your key receives a 404 deprecation error)
   - Optional overrides: `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `FALLBACK_BASE_URL`, `FALLBACK_API_KEY`, `FALLBACK_MODEL`
   - Optional: `MCP_ALLOWED_HOSTS` = `<your-app>.azurewebsites.net` (leave blank to allow any proxy hostname)
   - Optional: `MCP_SERVER_URL` = `http://127.0.0.1:8000/mcp` (or leave blank to derive from request host)
   - Click **Apply** and restart the app.
7. Open the Web App **Overview** → click **Download publish profile**.
8. In your GitHub repo → **Settings → Secrets and variables → Actions → New repository secret**:
   - `AZURE_WEBAPP_NAME` = `<your-app-name>`
   - `AZURE_WEBAPP_PUBLISH_PROFILE` = contents of the downloaded publish profile file.
9. Push to `main` (or trigger **Actions → Deploy Backend to Azure App Service → Run workflow**). It runs `pytest` + `evals/run_mcp.py`, then deploys `backend/` including `twiggy_genie_v1/`. On startup, tables are created and restaurants/dishes are seeded idempotently if empty.

### C. Vercel (Frontend)
1. Go to [vercel.com](https://vercel.com) → **Add New… → Project** → import this GitHub repo.
2. Set **Root Directory** to `frontend`. Framework Preset: **Other** (no build or install command).
3. Update `frontend/config.js` with your live Azure backend origin (no trailing slash), commit, and push:
   ```js
   window.TWIGGY_API_BASE = "https://<your-app>.azurewebsites.net";
   ```
4. Deploy on Vercel, copy your `https://<your-project>.vercel.app` URL, and set it as `CORS_ORIGINS` in Azure App Service settings (then restart Azure).

### D. Verify Live URLs
```bash
# 1. Token endpoint
TOKEN=$(curl -s -X POST https://<your-app>.azurewebsites.net/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}' | python3 -c "import sys,json; print(json.load(sys.stdin)['token'])")

# 2. Full scripted MCP eval against the live Azure URL
cd backend && ../.venv/bin/python evals/run_mcp.py --base-url https://<your-app>.azurewebsites.net

# 3. Chat SSE streaming check
curl -N -X POST https://<your-app>.azurewebsites.net/api/chat \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"message":"something nice"}'
```
