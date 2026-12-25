# Twiggy Genie
Local setup. Python 3.12, PostgreSQL 16. Install requirements.txt, set DATABASE_URL (postgresql+psycopg), and put the verified ZIP in data/raw/twiggy_genie_v1.zip per DATASET.md.
Run alembic upgrade head, python -m app.seed, then uvicorn app.main:app. Use a dedicated seeded test database for python -m pytest.
POST /api/eval/token with {"diet":"veg","city":"Bengaluru","allergens":[],"budget":500}. Send the returned token as Authorization: Bearer <token> to /api/restaurants or MCP Inspector at http://127.0.0.1:8000/mcp (Streamable HTTP). MCP exposes search_restaurants, get_menu, add_to_cart, view_cart, preview_order, place_order, track_order and cancel_order. Agent evaluations are pending.

## Deploy (free tier)

[Live API](https://twiggy-genie-68eb.onrender.com/docs) · [MCP endpoint](https://twiggy-genie-68eb.onrender.com/mcp)

Request a fresh test token in PowerShell. Keep it in memory and pass it as a Bearer credential.

```powershell
$base = "https://twiggy-genie-68eb.onrender.com"
$body = @{diet="veg"; city="Bengaluru"; allergens=@("peanut"); budget=500} | ConvertTo-Json
$session = Invoke-RestMethod "$base/api/eval/token" -Method Post -ContentType application/json -Body $body
$headers = @{Authorization="Bearer $($session.token)"}
Invoke-RestMethod "$base/api/restaurants" -Headers $headers
```

Use Neon Free PostgreSQL and a Render Free Web Service. Free services may sleep. Monitor availability without assuming continuous uptime.

1. Create a Neon Free database. Use its direct hostname (no -pooler). Set DATABASE_URL yourself in the local process and Render's environment settings. Replace the postgresql:// prefix with postgresql+psycopg:// and preserve TLS parameters and URL encoding. Do not write real credentials to a file.
2. From the project root with the verified ZIP in data/raw and the venv on PATH, run `alembic upgrade head` then `python -m app.seed` once against Neon. Expect 120 restaurants and 3000 dishes. Check counts in Neon's SQL editor with `SELECT (SELECT count(*) FROM restaurants), (SELECT count(*) FROM dishes);`. Switch the local shell back to a dedicated test database before running pytest.
3. Connect main to a Render Free Web Service. Select Python 3, repository root, build command `pip install -r requirements.txt`, health check path `/ping`, and start command:
   ```sh
   alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port $PORT
   ```
   Set PYTHON_VERSION=3.12.10 and DATABASE_URL. Render supplies PORT and RENDER_EXTERNAL_HOSTNAME. The latter adds the exact public host to MCP's allowlist. POSTGRES_PASSWORD is local Compose only. No model keys are used yet.
4. Run `python scripts/smoke_public.py https://YOUR-SERVICE.onrender.com`. Each run creates a fresh eval account. Expect seven PASS lines. Use Inspector with Streamable HTTP, /mcp and a fresh bearer as above. Never publish tokens.
5. An optional free HTTP monitor can check /ping every five minutes. It does not query Neon or verify database readiness. Use /health for a DB check. Allow for cold starts and provider quotas.

## Ordering
Display the entire preview to the human and wait for explicit approval. Above Rs 2,000, ask for a second approval of the exact total and pass total_paise as acknowledge_total_paise. Retry an uncertain placement with the same confirmation ID. A fresh preview cannot authorize a second purchase of a checked-out cart.
The UI edits quantities with PATCH /api/cart/items/{dish_id} and a JSON quantity. DELETE that item or DELETE /api/cart to clear. MCP add_to_cart supports mode add (default increment), set (absolute quantity, zero removes), and remove (delete the existing line). Clear remains REST-only. Acknowledge totals in integer paise, for example acknowledge_total_paise=217600 for Rs 2176.
Run `python scripts/smoke_flow.py BASE_URL` only against a simulator. This creates an evaluation identity and places, tracks and cancels one simulated order.

## Optional browser voice controls

Where supported, press the microphone to dictate in English (India), review the draft, then press Send. Dictation alone cannot approve, decline or place an order. Read replies aloud starts off. Microphone and playback controls appear independently when the browser supports them. Speech recognition may require microphone permission and may be processed by the browser vendor. Twiggy uses no separate speech service or key.

## Temporary restrictions

Genie shows the active temporary diet and allergens above the message box. They also appear in the authenticated `GET /api/genie/state` response under `temporary_restrictions`. For example, “Jain, dairy-free for this order” applies until checkout or cart clear. “No peanuts today” lasts until midnight in India. Unqualified allergy restrictions carry across orders until reset.

Send `reset temporary restrictions` to clear temporary rules and withdraw a pending checkout preview. Your saved profile restrictions still apply.

## Genie backend
Default FakeLLM needs no key. Use GENIE_MCP_BASE=http://127.0.0.1:18767 with a single local worker on that port. POST /api/genie/chat with a bearer token and a JSON message. Fake examples include "add D0618", "checkout", "track <order UUID>" and "cancel <order UUID>". The preview and awaiting_consent events carry a confirmation_id. POST it to /api/genie/consent with decision approve, decline or cancel. High-value approvals need another approve with acknowledge_total_paise. GET /api/genie/state recovers the current prompt. Use "I prefer spicy" for explicit preference storage. GET /api/genie/preferences and DELETE /api/genie/preferences/{id} manage preferences.

For free accounts only, GENIE_PROVIDER=free enables the optional Gemini OpenAI-compatible endpoint (GENIE_MODEL defaults to gemini-3.1-flash-lite, GEMINI_API_KEY) and optional Groq fallback (GROQ_API_KEY). Keep credentials in process environment only. No account quota or billing status is detectable here. Transport retries apply to model calls only.

Run python -m evals.run --genie against the local FakeLLM on port 18767. A scripted user selects a dish and sends consent for orderable scenarios. This is an integration exercise, not a model benchmark.
