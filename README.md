# Twiggy Genie

Food-ordering platform with a shared SQLAlchemy service layer, an official MCP Python SDK v2 (`MCPServer`) server at `/mcp`, a custom max-8-step Genie tool loop (no agent framework), and a plain HTML/CSS/JS frontend.

- **`backend/`** — FastAPI, SQLAlchemy, MCP server, dataset, scripts, evals, tests. Hosted manually on **Azure App Service** (`twiggy-genie-backend`, Linux, Python 3.12, Basic B1, India South Central):
  `https://twiggy-genie-backend-grfcgxatbcfsacda.indiasouthcentral-01.azurewebsites.net`
- **`frontend/`** — plain HTML, CSS, and JavaScript. Deployed on **Vercel**.
- **Database** — **Supabase PostgreSQL** in production (Transaction Pooler port `6543` with automatic `NullPool` + SSL, or Session Pooler port `5432` with small pool); **SQLite** for local dev and tests.
- **LLM** — Google Gemini via its OpenAI-compatible endpoint (`GEMINI_API_KEY`, `GEMINI_MODEL=gemini-2.5-flash`). Optional `LLM_*` overrides (e.g. local Ollama) and `FALLBACK_*`. Frontend never receives any API key or DB credential.
- **Requirements & cost doc** — see [SRD.md](SRD.md).

## Repository Layout

```
frontend/
  index.html          # Plain HTML/CSS/JS UI (cards, SSE tracking, feedback, usuals, optional location)
  config.js           # Auto-selects local vs Azure backend origin (no secrets, no build step)
  vercel.json
backend/
  app/                # FastAPI, service layer, MCP v2 server, Genie loop, models
  evals/              # run_mcp.py (no LLM), run.py (full intent eval -> RESULTS.md)
  scripts/            # check_tool_calling.py, summarize_feedback.py
  tests/              # pytest suite (isolated temp SQLite DB via tests/conftest.py)
  twiggy_genie_v1/    # restaurants.json, dishes.json, intents.json
  requirements.txt
  pytest.ini
  .env.example
```

> **Note:** GitHub Actions Azure deployment has been removed in favor of manual deployment via Azure CLI (see Section 4).

## 1. Local Setup (SQLite)

```bash
# From repo root
uv venv --python python3.12 .venv
uv pip install --python .venv/bin/python -r backend/requirements.txt

cp backend/.env.example backend/.env
# Edit backend/.env and set GEMINI_API_KEY (keep .env untracked)

# Seed local SQLite (idempotent — safe to run twice; never erases users or orders)
cd backend
../.venv/bin/python -m app.seed

# Start FastAPI (also serves frontend/ at / when present)
../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

- UI: `http://127.0.0.1:8000/`
- Health: `http://127.0.0.1:8000/health`
- MCP (Streamable HTTP, Bearer auth): `http://127.0.0.1:8000/mcp`
- Swagger docs: `http://127.0.0.1:8000/docs`

All REST endpoints, `/mcp`, and `evals/run_mcp.py` work **without any LLM**.

### Optional Location ("Use my location")
- Calls the browser Geolocation API **only on click** (never on page load) for ETA estimates.
- Handles denied, unavailable, and timeout errors by keeping the city-centre default.
- Rounds coordinates to 3 decimals (~110 m), picks nearest dataset city from restaurant coordinates, rejects >30 km without changing anything, asks before switching city (clearing cart + cancelling confirmations), lets users remove saved coords (`DELETE /api/profile/location`), keeps text delivery address unchanged, and never exposes coords to the LLM or MCP tools.

## 2. Test Token & MCP Inspector

```bash
curl -s -X POST http://127.0.0.1:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Connect MCP Inspector (`npx @modelcontextprotocol/inspector`):
- Transport: **Streamable HTTP**
- URL: `https://twiggy-genie-backend-grfcgxatbcfsacda.indiasouthcentral-01.azurewebsites.net/mcp` (or `http://127.0.0.1:8000/mcp` locally)
- Header: `Authorization: Bearer <your_token>`

Tools: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`.

## 3. Tests & Evals

```bash
cd backend

# Pytest suite (uses isolated temp SQLite DB via tests/conftest.py)
../.venv/bin/python -m pytest -v

# No-LLM scripted MCP eval (local or pass --base-url <azure-url>)
../.venv/bin/python evals/run_mcp.py

# Tool-calling smoke check on configured Gemini model
../.venv/bin/python scripts/check_tool_calling.py

# Full intent eval (resumable, writes RESULTS.md)
../.venv/bin/python evals/run.py --delay 1.5

# Feedback counts and average delivered-order rating
../.venv/bin/python scripts/summarize_feedback.py
```

Verified local checks (real numbers):
- `pytest -v`: **32/32 passed** (diet/allergen blocking, negated restriction safety, optional location & privacy, Supabase Transaction/Session pooler engine selection, production SQLite guard, health endpoint hygiene, frontend config URL check, seed idempotency, usuals, feedback isolation/summary, `/api/eval/token` rate limit, unknown `expect` key failure, live MCP v2 flow).
- `evals/run_mcp.py`: **11/11 passed**.
- **Gemini live note (2026-12-27):** Google's OpenAI-compatible endpoint returned HTTP 404 for `models/gemini-2.5-flash` ("no longer available to new users", recommending `gemini-3.5-flash-lite`). `GEMINI_MODEL` remains `gemini-2.5-flash` until you explicitly choose to switch.

## 4. Production Deployment Guide

### A. Supabase PostgreSQL (Database Only)
1. Use your Supabase project (`vlwnukduqxqxhnyoenug`). **Rotate your DB password immediately** if it was ever shared in chat.
2. When building `DATABASE_URL`, **URL-encode special characters** in the password (for example, replace `@` with `%40`, or use an alphanumeric password).
3. Transaction Pooler URI format (port `6543`, automatically configures `NullPool` + `sslmode=require` with `psycopg2`):
   ```
   postgresql://postgres.vlwnukduqxqxhnyoenug:<URL_ENCODED_PASSWORD>@aws-1-eu-west-1.pooler.supabase.com:6543/postgres?sslmode=require
   ```
4. Auth stays in Twiggy Genie (`scrypt` + `SHA-256` tokens). Do **not** enable Supabase Auth or expose DB credentials to `frontend/`.
5. On startup, `init_db()` creates missing tables safely (`CREATE TABLE IF NOT EXISTS`, never drops data) and seeds only the restaurant/dish catalog when `restaurants` is empty (no test users or fake orders).

### B. Azure App Service Settings (`twiggy-genie-backend` in `twiggy-genie-rg`)
In **Azure Portal → `twiggy-genie-backend` → Settings → Environment variables**, set:
- `ENVIRONMENT` = `production` *(enforces non-SQLite `DATABASE_URL`!)*
- `DATABASE_URL` = your Supabase Transaction Pooler URI (with `?sslmode=require` and URL-encoded password)
- `GEMINI_API_KEY` = your Gemini API key
- `GEMINI_MODEL` = `gemini-2.5-flash` *(or approved active model)*
- `CORS_ORIGINS` = `https://<your-vercel-project>.vercel.app` *(exact origin, no trailing slash)*
- Optional: `AUTO_SEED_CATALOG=true` (default), `DB_SSLMODE=require` (default), `FALLBACK_*`, `MCP_ALLOWED_HOSTS=twiggy-genie-backend-grfcgxatbcfsacda.indiasouthcentral-01.azurewebsites.net`

In **Settings → Configuration → General settings**:
- **Startup Command:** `python -m uvicorn app.main:app --host 0.0.0.0 --port 8000`
- **SCM_DO_BUILD_DURING_DEPLOYMENT** = `true` (so Azure Oryx installs `requirements.txt` on zip deploy)

### C. Manual Azure CLI Deployment (from Mac)
```bash
# 1. Install Azure CLI if needed
brew install azure-cli

# 2. Log in and select subscription
az login
az account show   # or: az account set --subscription "<SUBSCRIPTION_NAME_OR_ID>"

# 3. Stage clean backend zip (excludes .env, *.db, __pycache__, eval outputs)
rm -rf /tmp/twiggy_deploy /tmp/twiggy_deploy.zip
mkdir -p /tmp/twiggy_deploy
cp -r backend/app backend/twiggy_genie_v1 backend/scripts backend/evals backend/requirements.txt /tmp/twiggy_deploy/
find /tmp/twiggy_deploy -type d -name "__pycache__" -exec rm -rf {} +
(cd /tmp/twiggy_deploy && zip -r /tmp/twiggy_deploy.zip .)

# 4. Deploy to existing Azure Web App (does NOT recreate resources)
az webapp deploy \
  --resource-group twiggy-genie-rg \
  --name twiggy-genie-backend \
  --src-path /tmp/twiggy_deploy.zip \
  --type zip

# 5. Verify/set startup command & restart
az webapp config set \
  --resource-group twiggy-genie-rg \
  --name twiggy-genie-backend \
  --startup-file "python -m uvicorn app.main:app --host 0.0.0.0 --port 8000"
az webapp restart --resource-group twiggy-genie-rg --name twiggy-genie-backend

# 6. Tail logs & clean temp files
az webapp log tail --resource-group twiggy-genie-rg --name twiggy-genie-backend
rm -rf /tmp/twiggy_deploy /tmp/twiggy_deploy.zip
```

### D. Vercel Frontend
- Root Directory: `frontend`, Framework Preset: **Other** (no build command).
- Because `frontend/` is pure static HTML/JS with no build step, Vercel **does not inject `VITE_*` / `process.env` variables**. `frontend/config.js` auto-selects:
  - `""` (same origin) on `localhost:8000` / `127.0.0.1:8000`
  - `"http://127.0.0.1:8000"` on any other local port
  - `"https://twiggy-genie-backend-grfcgxatbcfsacda.indiasouthcentral-01.azurewebsites.net"` on Vercel / production
- **No Vercel environment variables are required.** Never put `GEMINI_API_KEY` or `DATABASE_URL` in Vercel.

### E. Verify Production URL
```bash
curl -s https://twiggy-genie-backend-grfcgxatbcfsacda.indiasouthcentral-01.azurewebsites.net/health
cd backend && ../.venv/bin/python evals/run_mcp.py \
  --base-url https://twiggy-genie-backend-grfcgxatbcfsacda.indiasouthcentral-01.azurewebsites.net
```

## 5. Troubleshooting
- **Startup fails with `ENVIRONMENT=production requires DATABASE_URL`:** Set `DATABASE_URL` in Azure App Service environment variables and restart.
- **SQLAlchemy hostname parse error on Supabase URL:** An unencoded `@`, `:`, `/`, `?`, or `#` is inside your password. URL-encode `@` as `%40` or rotate to an alphanumeric password.
- **CORS error from Vercel:** Ensure `CORS_ORIGINS` matches your exact `https://<project>.vercel.app` origin with no trailing slash, then restart Azure.
- **Gemini returns 404 or 429:** Confirm `GEMINI_API_KEY` is valid and `GEMINI_MODEL` is active for your key in Google AI Studio.
