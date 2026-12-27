# Twiggy Genie — Software Requirements Document (SRD)

**Version:** 1.0  
**Last updated:** 2026-12-27  
**Pricing check date:** 2026-12-27

## 1. Purpose

Twiggy Genie is a small, reliable, rule-enforced food-ordering web app built for the **India AI Open hackathon**. It pairs a FastAPI + SQLAlchemy backend and official MCP Python SDK v2 server with a custom max-8-step tool-calling chat assistant (Genie) and a plain HTML/CSS/JS frontend. All safety rules (diet, allergens, closed restaurants, price caps, confirmations, user isolation) are enforced in backend code independent of the LLM.

## 2. Users

- **End users (diners):** sign up, set dietary/allergen preferences and optional ETA location, browse or chat to find safe meals, review an order summary card, place/track/cancel orders, reorder usuals, and leave feedback.
- **Automated evaluators / MCP clients:** obtain scoped test tokens via `POST /api/eval/token` and connect directly to `/mcp` over Streamable HTTP.
- **Developers / maintainers:** run unit tests, scripted MCP checks (`evals/run_mcp.py`), end-to-end intent evals (`evals/run.py`), and feedback summaries (`scripts/summarize_feedback.py`).

## 3. Main Features

- Email/password sign up & login (`scrypt` password hashes, `SHA-256` token hashes).
- User profile: text delivery address, city, diet (`veg`, `jain`, `eggetarian`, `nonveg`), allergens, budget warning, and optional browser location for ETA only.
- Restaurant search (city, cuisine, veg/diet, price, rating, ETA, spice, query), menus, single-restaurant carts (`quantity=0` removes), and order placement/tracking/cancellation.
- MCP server (`MCPServer`, SDK v2) over Streamable HTTP at `/mcp` with per-user Bearer auth and 8 typed tools.
- Genie streaming chat (SSE) with visible tool loading states, Stop/Retry, Order Summary Card built from `preview_order`, Order Receipt Card, and negation-safe chat restriction handling.
- Live SSE order tracking timeline (`PLACED`, `ACCEPTED`, `PREPARING`, `OUT_FOR_DELIVERY`, `DELIVERED`, or `CANCELLED`) with ETA countdown and reconnect.
- `"Your usual"` quick reorder list from past non-cancelled orders (re-checked against current rules).
- REST-only feedback: thumbs up/down + optional comment on chat replies; 1–5 star ratings on delivered orders.

## 4. Functional Requirements

| ID | Requirement | Enforced Where |
|---|---|---|
| FR-1 | Block dishes breaking user diet (`veg`, `jain`, `eggetarian`) or containing user allergens at add, preview, and place. | `service.py` (REST & MCP) |
| FR-2 | Ignore negated restrictions in chat (e.g., `"I'm not allergic to peanuts"`). Enforce positive restrictions and display them. | `genie.py`, `service.py` |
| FR-3 | Request price limits act as a hard cap (`max_total`); profile budget only warns. | `service.py`, `genie.py` |
| FR-4 | Reject orders from restaurants with `is_open=false`. Optional `open_hours` check behind `CHECK_OPEN_HOURS=false`. | `service.py` |
| FR-5 | `place_order` requires a single-use, 5-minute `confirmation_id` from `preview_order` tied to user and exact cart hash. | `service.py` |
| FR-6 | Orders above ₹2000 require a second `preview_order(confirm_high_value=true)` and a second explicit user "yes" in Genie. | `service.py`, `genie.py` |
| FR-7 | `Restaurant.description` (prompt-injection surface) is never returned by any tool or sent to the LLM. | `schemas.py`, `service.py` |
| FR-8 | Every cart, order, location, and feedback query is scoped to the authenticated user. No MCP tool can alter address or location. | `service.py`, `mcp_server.py`, `main.py` |
| FR-9 | Optional browser location runs only on button click, rounds coords to 3 decimals, rejects >30 km from all dataset cities, asks before city switch (clearing cart + cancelling confirmations), cancels pending confirmations on any location/city change, supports removal, keeps text address unchanged, and never exposes coords to LLM or MCP. | `service.py`, `main.py`, `frontend/index.html` |
| FR-10 | Order status advances by elapsed time simulator; cancel allowed only in `PLACED` or `ACCEPTED`. | `service.py` |
| FR-11 | Feedback comments never enter any LLM prompt. Order ratings allowed only on `DELIVERED` orders owned by the user. | `service.py`, `main.py` |
| FR-12 | Rate-limit `POST /api/eval/token` per IP without blocking ~50 test calls (default `120` per `60s`). | `main.py` |

## 5. Non-Functional Requirements

- **Simplicity:** single FastAPI process, 1 instance, 1 worker; plain HTML/CSS/JS frontend; no Docker, microservices, chart library, or agent framework.
- **Security & privacy:** hashed passwords and tokens; secrets only in `.env`, Azure App Service settings, and GitHub secrets; CORS restricted to Vercel domain in prod; no raw coordinates sent to LLM/MCP; no prompt-injection text exposed.
- **Reliability:** Stop aborts before `place_order` and shields in-flight `place_order`; SSE tracking auto-reconnects; LLM client retries rate limits with backoff and supports optional `FALLBACK_*`.
- **Portability:** SQLite locally and in tests; Supabase Postgres session pooler (`sslmode=require`, small pool) in production.
- **Observability & evals:** structured `evals/run_mcp.py` (no LLM) and resumable `evals/run.py` outputting `backend/evals/RESULTS.md` with real metrics.

## 6. Out of Scope

- Real payments, real delivery fleet dispatch, live GPS courier tracking, or paid maps/geocoding APIs.
- Voice ordering, group orders, long-term preference memory, Hinglish translation.
- Multi-worker / multi-instance horizontal scaling, Docker/Kubernetes, microservices.
- Supabase Auth (app keeps its own hashed email/password + bearer token auth).

## 7. Known Limits

- In-memory `_chat_states` and `_eval_token_hits` rate limiter live inside one Python process (reset on restart; suited to 1-instance, 1-worker deployment).
- Supabase Free projects auto-pause after 7 days of inactivity (use Pro for always-on production).
- Azure App Service F1 Free tier has a 60 CPU min/day cap and no SLA; cold starts can slow initial responses.
- Live LLM eval numbers (`backend/evals/RESULTS.md`) must be run with a currently active Gemini/Ollama model. On 2026-12-27, Google's API returned HTTP 404 for `models/gemini-2.5-flash` ("no longer available to new users", recommending `gemini-3.5-flash-lite`); `GEMINI_MODEL` is kept as `gemini-2.5-flash` until explicitly approved to change.
- Geolocation accuracy depends on the user's browser/device and is intentionally rounded to 3 decimal places (~110 m).
- Dataset is static (120 restaurants, 3,000 dishes across 6 cities); users >30 km from all dataset restaurants cannot use custom location.

## 8. Tools & Pricing Table

All prices checked on official pages on **2026-12-27** (USD unless noted).

| Tool | What we use it for | Plan used | Current cost | Key limits | Cost if we outgrow the plan | Official pricing source |
|---|---|---|---|---|---|---|
| **Azure App Service (Linux)** | Hosts FastAPI backend + `/mcp` (Python 3.12, 1 instance, 1 worker) | F1 Free (demo) / B1 Basic (Azure for Students) | **$0/mo** on F1; **~$13.14/mo** (~$0.018/hr, East US) on B1 (covered by **$100** Azure for Students 12-mo credit) | F1: shared, 1 GB RAM, 1 GB disk, **60 CPU min/day**, no SLA. B1: 1 vCPU, 1.75 GB RAM, 10 GB disk, no autoscale. Region rates vary. | Additional B1 instance: ~$13.14/mo each; Standard S1+ tier price **not verified** here | [Azure App Service Linux Pricing](https://azure.microsoft.com/en-us/pricing/details/app-service/linux/) · [Azure for Students](https://azure.microsoft.com/en-us/free/students/) |
| **Vercel** | Static hosting for `frontend/` (`index.html`, `config.js`) | Hobby | **$0/mo** | Non-commercial use only; **100 GB** Fast Data Transfer, **10 GB** Origin Transfer, **1M** CDN requests/mo; pauses/restricts on excess | Pro: **$20/seat/mo** (includes $20 credit, 1 TB transfer baseline) | [Vercel Pricing](https://vercel.com/pricing) · [Vercel Limits](https://vercel.com/docs/limits) |
| **Supabase** | Managed Postgres database only (session pooler, SSL) | Free | **$0/mo** | **500 MB** DB, **5 GB** egress, 2 projects, **pauses after 1 week inactive** | Pro: **$25/mo** (8 GB disk, 250 GB egress, $10 compute credit covering Micro instance, daily backups 7d, never pauses; +$0.125/GB extra DB) | [Supabase Pricing](https://supabase.com/pricing) |
| **Gemini API (`gemini-2.5-flash`, default configured)** | Hosted LLM via Google's OpenAI-compatible endpoint (`https://generativelanguage.googleapis.com/v1beta/openai/`); backend-only via `GEMINI_API_KEY` + `GEMINI_MODEL` | Free tier (Google AI Studio) | **$0** on free tier | Dynamic per-project RPM/TPM/RPD limits shown in AI Studio; free-tier prompts may be used to improve products. **Note (2026-12-27):** API returned HTTP 404 for `gemini-2.5-flash` for new users and recommended `gemini-3.5-flash-lite`. | Paid Flash tier (approx.): ~$0.30 / 1M input, ~$2.50 / 1M output tokens (verify live rate for exact active model in AI Studio before billing) | [Gemini API Pricing](https://ai.google.dev/gemini-api/docs/pricing) · [Gemini Rate Limits](https://ai.google.dev/gemini-api/docs/rate-limits) |
| **Ollama** | Optional local LLM inference override during dev/testing (set `LLM_BASE_URL=http://localhost:11434/v1`) | Local open-source (MIT license) | **$0** | Limited only by local hardware/RAM; model weights governed by model license | Optional Ollama Cloud: Pro **$20/mo**, Max **$100/mo** (not used here) | [Ollama Pricing](https://ollama.com/pricing) |
| **GitHub & Actions** | Git hosting, CI (`pytest` + `evals/run_mcp.py`), deploy to Azure | GitHub Free | **$0/mo** | Public repos: unlimited standard Linux runners. Private repos: **$12/mo** compute credit (~2,000 standard 2-core Linux min at **$0.006/min**) | Private overages: **$0.006/min** (Linux); GitHub Pro: **$18/mo** compute allowance (~3,000 min) | [GitHub Pricing](https://github.com/pricing) · [GitHub Actions Billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions) |
| **Python libraries** (`fastapi`, `uvicorn`, `sqlalchemy`, `pydantic`, `httpx`, `openai`, `python-dotenv`, `psycopg2-binary`, `mcp` v2, `jsonschema`, `pytest`) | Backend API, DB ORM, MCP server/client, LLM client, validation, tests | Open-source (MIT / Apache-2.0 / BSD / LGPL) | **$0** | License obligations only | **$0** | PyPI / respective licenses |
| **Google Antigravity** | AI development tool used to build/review this repo (not used at runtime) | Free individual tier | **$0/mo** | Weekly-refreshing baseline agent quota; unlimited tab completions | Google AI Pro: **$19.99/mo** (5-hr refresh); Ultra: **$99.99–$199.99/mo** | [Antigravity Pricing](https://antigravity.google/pricing) |

## 9. Cost Estimates (3 Scenarios)

### Shared Assumptions
- **LLM calls per chat turn:** 2.5 (search/menu/cart/preview tool loop + final reply).
- **Avg tokens per LLM call:** 1,200 input tokens + 200 output tokens.
- **Static frontend transfer per visit:** ~60 KB (`index.html` ~50 KB + `config.js` + headers).
- **Database growth:** ~1 MB base catalog (120 restaurants + 3,000 dishes) + ~10 KB per active user (profile, orders, feedback).
- **CI deploys:** 20 runs/month × ~2 min each = 40 Linux runner minutes/month (`40 × $0.006 = $0.24`, inside GitHub Free allowance).
- **Commercial caveat:** Vercel Hobby is non-commercial; switch to Vercel Pro ($20/mo) for commercial launches. Gemini API free tier uses prompts for product improvement; switch to a paid/private endpoint if strict data privacy is required.

### Case 1: Hackathon Demo (~15 users/judges)
- **Usage:** 15 users × 10 turns = 150 turns + 80 eval turns = **230 turns** → `230 × 2.5 = 575` LLM calls → `0.69M` input + `0.115M` output tokens.
- **Frontend egress:** `15 × 5 visits × 60 KB = 4.5 MB` (≪ 100 GB Hobby limit).
- **Database size:** `1 MB + 15 × 10 KB ≈ 1.15 MB` (≪ 500 MB Free limit).
- **Monthly total:**
  - Azure App Service F1: **$0.00** *(or B1: ~$13.14/mo drawn from $100 Students credit → **$0.00 out-of-pocket**)*
  - Vercel Hobby: **$0.00**
  - Supabase Free: **$0.00**
  - Gemini API free tier (`gemini-2.5-flash` configured; see §10 model-availability note): **$0.00**
  - GitHub Actions: **$0.00**
  - **Total: $0.00/mo** (out-of-pocket)

### Case 2: ~100 Monthly Active Users
- **Usage:** 100 users × 30 turns/mo = **3,000 turns/mo** → `3,000 × 2.5 = 7,500` LLM calls → `9.0M` input + `1.5M` output tokens/mo.
- **Frontend egress:** `100 × 10 visits × 60 KB = 60 MB/mo` (≪ 100 GB).
- **Database size:** `1 MB + 100 × 10 KB ≈ 2 MB` (≪ 500 MB).
- **Monthly total:**
  - Azure App Service B1 (dedicated, avoids F1 60 CPU min/day limit): **~$13.14/mo** *($0 out-of-pocket while Students credit lasts)*
  - Vercel Hobby (non-commercial): **$0.00** *(or Pro **$20.00/mo** if commercial)*
  - Supabase Free: **$0.00** *(note: pauses after 7 days idle; Pro **$25.00/mo** if always-on/backups required)*
  - Gemini API free tier (`gemini-2.5-flash` configured; see §10 note): **$0.00** *(if within AI Studio RPM/RPD limits)*
  - GitHub Actions: **$0.00**
  - **Total: ~$13.14/mo** (non-commercial, free DB & LLM; **$0 out-of-pocket** with Students credit).

### Case 3: ~1,000 Monthly Active Users
- **Usage:** 1,000 users × 30 turns/mo = **30,000 turns/mo** → `30,000 × 2.5 = 75,000` LLM calls → `90.0M` input + `15.0M` output tokens/mo.
- **Frontend egress:** `1,000 × 10 visits × 60 KB = 600 MB/mo` (≪ 100 GB / 1 TB).
- **Database size:** `1 MB + 1,000 × 10 KB ≈ 11 MB` (≪ 8 GB Pro limit).
- **Monthly total:**
  - Azure App Service B1 (1 instance; scale-out requires external session/rate-limit store): **~$13.14/mo**
  - Supabase Pro (no auto-pause, daily backups): **$25.00/mo**
  - Vercel Hobby: **$0.00** non-commercial *(or Vercel Pro: **$20.00/mo** if commercial)*
  - GitHub Actions: **$0.00** *(within Free $12/mo allowance)*
  - Gemini API (`gemini-2.5-flash` configured; 90M in + 15M out tokens/mo): likely exceeds free-tier RPM/RPD during peaks; exact billed rate depends on the active replacement model (**not verified** for `gemini-2.5-flash` new users; confirm in AI Studio).
  - **Infrastructure subtotal: ~$38.14/mo** (non-commercial) or **~$58.14/mo** (with Vercel Pro) **+ LLM cost (depends on tier/model)**.

## 10. Gemini API Integration Details

- **Provider & endpoint:** Google Gemini via its OpenAI-compatible Chat Completions endpoint (`https://generativelanguage.googleapis.com/v1beta/openai/`).
- **Configured model:** `gemini-2.5-flash` (Google AI Studio Free Tier).
- **Required environment variables (backend only — never exposed to `frontend/`):**
  - `GEMINI_API_KEY` — API key from Google AI Studio (stored locally in untracked `backend/.env`; in production as an Azure App Service Application Setting).
  - `GEMINI_MODEL` — defaults to `gemini-2.5-flash`.
  - Optional overrides: `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` (if set, they take precedence over `GEMINI_*` — used for local Ollama or custom OpenAI-compatible endpoints) and `FALLBACK_BASE_URL`, `FALLBACK_API_KEY`, `FALLBACK_MODEL`.
- **Client initialization:** `backend/app/config.py` resolves `GEMINI_API_KEY` / `GEMINI_MODEL` into `LLM_*`, and `backend/app/llm.py` builds `AsyncOpenAI(base_url=..., api_key=..., timeout=60.0, max_retries=0)`.
- **Components using Gemini:**
  - `backend/app/genie.py` — Genie's custom max-8-step chat tool-calling loop, invoking the 8 MCP tools at `/mcp` via `httpx2` + `ClientSession`.
  - `backend/scripts/check_tool_calling.py` — one-shot tool-calling smoke check.
  - `backend/evals/run.py` — end-to-end intent evaluation runner.
  - *Not using Gemini:* `backend/app/mcp_server.py`, `backend/app/service.py`, `backend/evals/run_mcp.py`, `frontend/`, and feedback endpoints all run without any LLM.
- **Error handling (`backend/app/llm.py`):**
  - **Missing API key:** if targeting `generativelanguage.googleapis.com` with an empty key, fails immediately with a clear `LLMUnavailableError` instead of retrying.
  - **Auth / permission errors (401/403):** fails immediately with a friendly configuration message (no wasted retries).
  - **Rate limits (429) & transient errors (408/5xx/timeouts):** retried up to 3 times with exponential backoff + jitter, then falls back to `FALLBACK_*` if configured; returns a friendly rate-limit message to the UI if exhausted.
  - **Reasoning text:** stripped via `strip_reasoning(...)` and `reasoning_content` is ignored so internal thoughts never reach the user.
- **Local setup:** copy `backend/.env.example` to `backend/.env`, set `GEMINI_API_KEY` and `GEMINI_MODEL`, keep `.env` untracked (covered by `.gitignore`), and verify with `python scripts/check_tool_calling.py`.
- **Azure production config:** deploy manually via Azure CLI (`az webapp deploy`) to existing `twiggy-genie-backend` (`twiggy-genie-rg`, Linux, Python 3.12, Basic B1, India South Central). Add `ENVIRONMENT=production`, `DATABASE_URL` (Supabase Transaction Pooler port `6543`, automatic `NullPool` + SSL, URL-encoded password), `GEMINI_API_KEY`, `GEMINI_MODEL`, and exact Vercel `CORS_ORIGINS` under **App Service → Settings → Environment variables** (do not overwrite unrelated Azure settings). Startup command: `python -m uvicorn app.main:app --host 0.0.0.0 --port 8000`.
- **Frontend API origin:** static Vercel hosting uses `frontend/config.js` (no build step / no `VITE_*` variables), which auto-selects local vs `https://twiggy-genie-backend-grfcgxatbcfsacda.indiasouthcentral-01.azurewebsites.net`. No secrets are ever placed in Vercel.
- **Verified model availability caveat (2026-12-27):** `/v1beta/openai/models` lists `models/gemini-2.5-flash`, but a live `chat/completions` probe returned HTTP 404: *"This model models/gemini-2.5-flash is no longer available to new users. Please update your code to use models/gemini-3.5-flash-lite."* Alternative `gemini-3.5-flash-lite` responded HTTP 200 OK (and `gemma-4-26b-a4b-it`, `gemma-4-31b-it` are also listed). `GEMINI_MODEL` remains `gemini-2.5-flash` until you explicitly choose to switch.
