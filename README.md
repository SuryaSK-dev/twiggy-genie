# Twiggy Genie
Local setup. Python 3.12, PostgreSQL 16. Install requirements.txt, set DATABASE_URL (postgresql+psycopg), and put the verified ZIP in data/raw/twiggy_genie_v1.zip per DATASET.md.
Run alembic upgrade head, python -m app.seed, then uvicorn app.main:app. Use a dedicated seeded test database for python -m pytest.
POST /api/eval/token with {"diet":"veg","city":"Bengaluru","allergens":[],"budget":500}. Send the returned token as Authorization: Bearer <token> to /api/restaurants or MCP Inspector at http://127.0.0.1:8000/mcp (Streamable HTTP). MCP exposes search_restaurants, get_menu, add_to_cart, view_cart, preview_order, place_order, track_order and cancel_order. See [measured evaluations](#measured-evaluations) below.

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
   Set PYTHON_VERSION=3.12.10 and DATABASE_URL. Render supplies PORT and RENDER_EXTERNAL_HOSTNAME. The latter adds the exact public host to MCP's allowlist. POSTGRES_PASSWORD is local Compose only. The default FakeLLM needs no provider keys.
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
Login allows ten failed attempts per email in a rolling 15-minute window. Evaluation token creation uses a separate per-process limit of 120 requests per minute, adjustable with `EVAL_TOKEN_RPM`. Both counters reset on restart.

Default FakeLLM needs no key. Use GENIE_MCP_BASE=http://127.0.0.1:18767 with a single local worker on that port. POST /api/genie/chat with a bearer token and a JSON message. Fake examples include "add D0618", "checkout", "track <order UUID>" and "cancel <order UUID>". The preview and awaiting_consent events carry a confirmation_id. POST it to /api/genie/consent with decision approve, decline or cancel. High-value approvals need another approve with acknowledge_total_paise. GET /api/genie/state recovers the current prompt. Use "I prefer spicy" for explicit preference storage. GET /api/genie/preferences and DELETE /api/genie/preferences/{id} manage preferences.

For free accounts only, GENIE_PROVIDER=free enables the optional Gemini OpenAI-compatible endpoint (GENIE_MODEL defaults to gemini-3.1-flash-lite, GEMINI_API_KEY) and optional Groq fallback (GROQ_API_KEY). Keep credentials in process environment only. No account quota or billing status is detectable here. Transport retries apply to model calls only.

Run python -m evals.run --genie against the local FakeLLM on port 18767. A scripted user selects a dish and sends consent for orderable scenarios. This is an integration exercise, not a model benchmark.

## Measured evaluations

On 25 December 2026, Gemini 3.1 Flash-Lite completed **40/40** in one local run at commit `7e45591`. We scored the 40 supplied sample intents with our own labels and database auditor. These results do not measure the organizer's hidden tests or guarantee the same result on another run.

| Metric | Measured result |
|---|---|
| Successful outcomes | 17/17 orders, 16/16 refusals, 7/7 clarifications |
| Constraint violations / preference misses | 0 / 0 |
| MCP calls | 154 total, 3.85 per intent |
| End-to-end latency | p50 7,001.98 ms, p95 31,686.42 ms |
| Provider requests | 78 Gemini attempts, 73 answers, 5 timeouts, 0 fallbacks |
| Tokens | 184,298 input + 2,177 output = 186,475 total. Thinking tokens unreported. |
| Actual spend | Rs 0 on the free tier, without a billing lookup |
| Equivalent paid-price estimate | USD 0.04934 at [standard text pricing](https://ai.google.dev/gemini-api/docs/pricing#gemini-3.1-flash-lite) |

Earlier full runs on older code scored **33/40**, **39/40** and **38/40**. In the 33/40 run, intents 13 and 27 requested dessert under Rs 150. The search and retry used `max_price_paise=150` (Rs 1.50) and returned no eligible restaurants. Commit `a89ea2d` made the customer's rupee limit authoritative for both searches and documented paise in the tool schema. The 40/40 run sent `15000` paise for both intents and both passed.

Source: local `evals/results/real-20261225T020648351861Z.md` and its `.metrics.json`, with per-intent traces. Raw results are Git-ignored. See [the local Gemini runbook](RUNBOOK_GEMINI.md) for setup and [the evaluation notes](evals/SUMMARY.md) for scoring and cost assumptions.


## Supported Hinglish phrases

- `300 ke andar`, `300 tak` and `300 ke tak` set a ₹300 cap. Substitute a whole rupee amount.
- `kam teekha` and `kam spicy` mean less spicy. `bina X` excludes X, for example `bina moongphali` excludes peanuts.
- For a single cart item, `isko ek kar do` sets quantity to one and `isko do kar do` sets it to two. English “do” alone has no quantity meaning.
- For a pending decision, send exactly `haan` or `haan ji` to approve, or `nahi` to decline. Case and surrounding whitespace are ignored. Questions such as `haan?` do nothing. Above ₹2,000 the second step still requires confirmation of the exact total.

These are specific shortcuts. Other Hinglish wording may be misunderstood.
