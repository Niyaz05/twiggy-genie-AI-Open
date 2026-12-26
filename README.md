# Twiggy Genie

Food-ordering system in one GitHub repository, split so the UI and the API can be deployed separately.

- `frontend/` — static HTML, CSS, and JavaScript. Deploy this directory on Vercel.
- `backend/` — FastAPI, SQLAlchemy, the MCP server, dataset, scripts, evals, and tests. Deploy this directory on Render.
- SQLite stays the database (`backend/twiggy.db` by default). There is no Postgres migration in this layout.

The API and MCP tools behave as before. REST and the official MCP Python SDK (v2) Streamable HTTP server at `/mcp` share one service layer. The Genie chat loop is still a custom max-8-step tool loop. When you run the API locally from this repo, it also serves `frontend/index.html` at `/`.

## Layout

```
frontend/
  index.html          # UI (styles are inline)
  config.js           # public API origin; empty means same origin
  vercel.json
backend/
  app/                # FastAPI app, service layer, MCP server, models
  tests/              # pytest suite
  scripts/            # tool-calling check
  evals/              # intent runner
  twiggy_genie_v1/    # restaurants, dishes, intents
  requirements.txt
  pytest.ini
  Procfile
  runtime.txt
  .env.example
render.yaml           # Render blueprint (rootDir: backend)
```

The hackathon PDF and the original dataset zip stay at the repository root. They are not part of either deploy.

## 1. Setup

Run Python commands from `backend/` so `app` imports resolve.

```bash
# From the repository root
uv venv --python python3.12 .venv
uv pip install --python .venv/bin/python -r backend/requirements.txt

# Configure environment (never commit .env)
cp backend/.env.example backend/.env

# Seed SQLite (idempotent; keeps IDs R001–R120 and D0001–D3000)
cd backend
../.venv/bin/python -m app.seed
```

The dataset is `backend/twiggy_genie_v1/`. If `backend/data/restaurants.json` exists, that directory is used instead. Override with `DATA_DIR` (relative paths are resolved from `backend/`).

Check tool calling on the configured model:

```bash
cd backend
../.venv/bin/python scripts/check_tool_calling.py
```

### Configure Gemma 4 (OpenAI-compatible client)

Put these in `backend/.env`. Use placeholders in git; put the real key only in the untracked `.env` or in the host’s secret store.

- **Local Ollama:**
  ```env
  LLM_BASE_URL=http://localhost:11434/v1
  LLM_API_KEY=ollama
  LLM_MODEL=<your tag from "ollama list">
  ```
- **Deployed Gemini API:**
  ```env
  LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
  LLM_API_KEY=<your Gemini API key>
  LLM_MODEL=gemma-4-31b-it
  ```
- Optional fallback (`FALLBACK_BASE_URL`, `FALLBACK_API_KEY`, `FALLBACK_MODEL`) is tried on errors or rate limits.

## 2. Run locally

```bash
cd backend
../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

- Web UI: `http://127.0.0.1:8000/` (served from `../frontend` when that folder is present)
- Health check: `http://127.0.0.1:8000/health`
- MCP endpoint (Streamable HTTP, Bearer auth): `http://127.0.0.1:8000/mcp`
- Swagger docs: `http://127.0.0.1:8000/docs`

To open the UI on its own, serve `frontend/` with any static server and set `window.TWIGGY_API_BASE` in `frontend/config.js` to `http://127.0.0.1:8000`. Leave that value empty when the API serves the page.

All MCP tools and REST endpoints work without an LLM.

## 3. Getting a test token

```bash
curl -s -X POST http://127.0.0.1:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Response:

```json
{"token":"tg_..."}
```

Passwords are hashed with `scrypt` and a random salt. Bearer tokens are hashed with `SHA-256` before storage.

## 4. Connecting MCP Inspector

1. Start Twiggy Genie (`uvicorn app.main:app --port 8000` from `backend/`).
2. Get a bearer token from `POST /api/eval/token`.
3. Launch MCP Inspector:
   ```bash
   npx @modelcontextprotocol/inspector
   ```
4. Configure:
   - **Transport:** Streamable HTTP
   - **URL:** `http://127.0.0.1:8000/mcp`
   - **Authentication / Header:** `Authorization: Bearer <your_token>`
5. Available tools (typed input and output schemas):
   - `search_restaurants`
   - `get_menu`
   - `add_to_cart` (`quantity=0` removes; one restaurant per cart)
   - `view_cart`
   - `preview_order` (5-minute single-use `confirmation_id`; totals above ₹2000 require `confirm_high_value=true`)
   - `place_order` (requires a valid `confirmation_id` matching the exact cart)
   - `track_order` (`PLACED`, `ACCEPTED`, `PREPARING`, `OUT_FOR_DELIVERY`, `DELIVERED`, or `CANCELLED`)
   - `cancel_order` (allowed only in `PLACED` or `ACCEPTED`)

## 5. Tests

```bash
cd backend
../.venv/bin/python -m pytest -v
```

Covers allergen and diet blocking (at add, preview, and place), closed restaurants and optional `CHECK_OPEN_HOURS`, missing, reused, expired, and changed-cart confirmation IDs, the ₹2000 double-confirmation rule, the hard price cap versus the profile budget warning, cross-user order isolation, cancel status rules, one restaurant per cart, prompt-injection `description` exclusion, Genie guard unit tests, and live Streamable HTTP MCP v2 integration tests.

## 6. Evals

```bash
cd backend
../.venv/bin/python evals/run.py --delay 1.5
../.venv/bin/python evals/run.py --resume --delay 1.5
```

Results are written next to the runner (`backend/evals/results.json`, progress in `backend/evals/progress.json`). Those files are gitignored.

## 7. Deploy the frontend on Vercel

1. Import this repository in Vercel.
2. Set **Root Directory** to `frontend`. Framework preset: Other. No build command and no install command. Output is the `frontend` directory itself.
3. Before deploying, set the API origin in `frontend/config.js`:

   ```js
   window.TWIGGY_API_BASE = "https://<your-render-service>.onrender.com";
   ```

   Leave it as `""` for same-origin local use. This value is public (it is the API host, not a secret). Do not put LLM keys in `frontend/`.
4. Deploy. Vercel serves `index.html` and `config.js`.

## 8. Deploy the backend on Render

1. Create a **Web Service** from this repository (or apply `render.yaml`).
2. Set **Root Directory** to `backend`.
3. **Build command:** `pip install -r requirements.txt`
4. **Start command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
5. **Python:** 3.12 (`backend/runtime.txt`).
6. Environment variables (dashboard only for secrets):
   - `DATABASE_URL=sqlite:///./twiggy.db` (default; file lives in the service working directory)
   - `CORS_ORIGINS=https://<your-vercel-domain>` (comma-separate extra origins if needed)
   - `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` for chat
7. On startup the API creates tables and seeds restaurants when the database is empty. The dataset in `backend/twiggy_genie_v1/` is part of the backend deploy.

SQLite on Render’s default disk is wiped when the service is redeployed or restarted onto a new instance. To keep the file, add a Render persistent disk and point `DATABASE_URL` at an absolute path on that disk, for example `sqlite:////data/twiggy.db`. This project does not switch the database to Postgres.

The Render service does not include `frontend/`. `/` then returns a short JSON message that the API is up. Use the Vercel URL for the UI.

## 9. Local split check

```bash
# Terminal 1 — API
cd backend && ../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000

# Terminal 2 — static UI (after setting TWIGGY_API_BASE in frontend/config.js)
cd frontend && python3 -m http.server 5173
```

Open `http://127.0.0.1:5173`. `CORS_ORIGINS` must allow that origin (`*` does).
