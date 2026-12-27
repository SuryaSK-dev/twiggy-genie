# Twiggy Genie

**The AI proposes, the backend decides.**

Twiggy Genie simulates food ordering through a web assistant and eight authenticated MCP tools. Both use the same FastAPI commerce services. The model proposes dishes. The backend checks the cart, restrictions and confirmation before placing an order.

[Open Genie](https://twiggy-genie-five-pearl.vercel.app) · [API docs](https://twiggy-genie-68eb.onrender.com/docs) · [MCP endpoint](https://twiggy-genie-68eb.onrender.com/mcp) · [Architecture](ARCHITECTURE.md) · [Reviewer map](docs/reviewer-map.md)

> **One local Gemini run at `6115e30`** — **40/40** sample intents and, separately, **12/14** real multi-turn scripts. The failures were **ordinal** (duplicate names) and **combined** (a second restaurant). Both sets informed development. An earlier Rs 150 search used 150 paise. Commit `a89ea2d` fixed it to 15,000 paise. [Detailed results](#measured-evaluations)

## Test logins

Open the [web app](https://twiggy-genie-five-pearl.vercel.app) and sign in with this shared demo account. It holds simulated data only.

- Email: `demo@twiggygenie.example`
- Password: `GenieDemo-2026`

You can also select **Try a demo** for a fresh account, or sign up. For API and MCP tests, request a token from `POST /api/eval/token` as shown below. Environment variable names are listed in [.env.example](.env.example) and [web/.env.example](web/.env.example).

## Feature status

"Live" means seen working on the deployed app or in MCP Inspector. "Tested" means covered in code or checked locally, with no recorded live check.

Feature | Status
---|---
M1 sign up, log in, profile | Live
M2 search, menus, carts, order lifecycle, closed restaurants | Ordering live; filters and lifecycle tested
M3 eight authenticated MCP tools with confirmation | Live
M4 natural-language ordering and confirmation | Live; quantity edits and swaps tested
M5 allergen, diet, budget and injection guardrails | Allergen, budget and injection notice live; others tested
M6 evaluation script and results | Run locally with Gemini
G1 streaming replies and tool trace | Live (application events, not model tokens)
G2 "your usual" memory | Tested
G3 live order tracking | Live
Voice | Input works in Chrome, not in Brave; read-aloud built
Hinglish | Listed phrases only
Time-of-day suggestions | Live; weather not used
Group orders | Not built

## AI usage log

AI tools did much of the work on this project.

Tool | Used for
---|---
ChatGPT Codex (coding agent) | Wrote the code, tests and documents and ran local checks
Claude | Planning, prompts for the coding agent, review of changes and reports, drafting of some documents
DeepSeek and ChatGPT | Outside review comments on the project
Gemini 3.1 Flash-Lite | The model inside Genie at run time

I directed the work, ran commands and live checks, and pushed the commits. Problems found in review included a rupee limit sent as paise and dietary phrases that the code rules missed; both were fixed. Results come from recorded runs and their limits are listed below.

## Try it in 60 seconds

### Browser

1. Open [Genie](https://twiggy-genie-five-pearl.vercel.app), select Try a demo and choose a Bengaluru vegetarian profile.
2. Send “Browse restaurants”, open a menu and choose an eligible item. Check the cart and ask for checkout.
3. Review the total and ETA. Decline to stop or confirm to simulate an order and follow its status. Cold starts can take longer.

### MCP Inspector

Request a fresh test token in PowerShell. Keep it in memory and pass it as a Bearer credential.
Only `POST /api/eval/token` defaults an omitted `budget` to Rs 500 (50,000 paise). Signup and profile updates still require a budget in rupees.

```powershell
$base = "https://twiggy-genie-68eb.onrender.com"
$body = @{diet="veg"; city="Bengaluru"; allergens=@("peanut"); budget=500} | ConvertTo-Json
$session = Invoke-RestMethod "$base/api/eval/token" -Method Post -ContentType application/json -Body $body
$headers = @{Authorization="Bearer $($session.token)"}
Invoke-RestMethod "$base/api/restaurants" -Headers $headers
```

1. Choose Streamable HTTP and enter `https://twiggy-genie-68eb.onrender.com/mcp`.
2. Set the `Authorization` header to `Bearer <token>` using the value of `$session.token` privately. If using a dedicated bearer field, enter only the token. Connect and list tools.
3. Try `search_restaurants`, `get_menu`, `add_to_cart` and `view_cart`. Follow [Ordering](#ordering) for `preview_order` and `place_order`, then use `track_order` or `cancel_order`.

For a scripted simulation, run `python scripts/mcp_demo.py https://twiggy-genie-68eb.onrender.com`. This creates an evaluation account and places, tracks and cancels a simulated order.

### Local setup and evaluation

Local setup. Python 3.12, PostgreSQL 16. Install requirements.txt, set DATABASE_URL (postgresql+psycopg), and put the verified ZIP in data/raw/twiggy_genie_v1.zip per DATASET.md.
Run alembic upgrade head, python -m app.seed, then uvicorn app.main:app. Use a dedicated seeded test database for python -m pytest.

For keyless checks, use a dedicated local seeded database in both terminals. Run `uvicorn app.main:app --host 127.0.0.1 --port 18767 --workers 1` with `GENIE_PROVIDER=fake` and `GENIE_MCP_BASE=http://127.0.0.1:18767`. In the second terminal run `python -m evals.run --genie` and separately `python -m evals.multiturn`. See [measured evaluations](#measured-evaluations) and the [web setup](web/README.md).

## Known limits

Limit | Why | What we would do
---|---|---
Plain MCP cannot prove human approval | A valid preview authorizes the client to submit. | Require a separate user-bound approval channel for external clients.
Display hours may disagree with availability | Only `is_open` controls restaurant availability. | Label hours as informational and flag inconsistent source data.
ETA is approximate | Missing coordinates fall back to the city centre. | Offer an optional delivery pin.
Restart clears recent chat and rate counters | Each worker keeps its own in-memory state. | Share expiring counters and minimal redacted context across workers.
“8 tak” becomes a Rs 8 budget | The shortcut interprets the number as rupees. | Ask whether the number means time or money.
Only single, clear restrictions get the local reply | The parser matches the whole statement. “No milk” skips search, while “No milk, get me lunch” continues ordering. | Test more mixed requests and clarify ambiguous ones.
Repeated model search ends with a question | The harness stops duplicate searches within a turn. | Show already retrieved dishes alongside the question.
Requesting a dish already in the cart can end in a general question | The intended quantity change can be unclear. | Ask whether to add one more or set a quantity.
Duplicate names can block “add the second one” | Genie may lose the intended menu reference and add nothing. | Bind ordinals to the last displayed list of dish IDs.
A second restaurant can lead to a general question | The cart accepts one restaurant and the agent can hit its step limit without explaining the conflict. | Explain the conflict immediately and ask before switching.
Tracking still uses database polling | SSE pushes to the browser while the server checks status on a timer. | Schedule reads near the next status boundary.

## With two more weeks

**Proposed work, not built.** In week one, fix the two multi-turn failures and add cases for duplicate names, quantities and restaurant changes. In week two, have a separate reviewer write fresh scenarios, freeze the implementation before running them and publish the failures alongside latency and safety metrics.

## Deploy (free tier)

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

Where supported, press the microphone to dictate in English (India), review the draft, then press Send. A dictated “yes” can approve a pending review only after you press Send. The exact-total rule still applies. Read replies aloud starts off. Microphone and playback controls appear independently when the browser supports them. Speech recognition may require microphone permission and may be processed by the browser vendor. Twiggy uses no separate speech service or key.

## Temporary restrictions

Genie shows the active temporary diet and allergens above the message box. They also appear in the authenticated `GET /api/genie/state` response under `temporary_restrictions`. For example, “Jain, dairy-free for this order” applies until checkout or cart clear. “No peanuts today” lasts until midnight in India. Unqualified allergy restrictions carry across orders until reset.

Send `reset temporary restrictions` to clear temporary rules and withdraw a pending checkout preview. Your saved profile restrictions still apply.

## Genie backend
Login allows ten failed attempts per email in a rolling 15-minute window. Evaluation token creation uses a separate per-process limit of 120 requests per minute, adjustable with `EVAL_TOKEN_RPM`. Both counters reset on restart.

Default FakeLLM needs no key. Use GENIE_MCP_BASE=http://127.0.0.1:18767 with a single local worker on that port. POST /api/genie/chat with a bearer token and a JSON message. Fake examples include "add D0618", "checkout", "track <order UUID>" and "cancel <order UUID>". The preview and awaiting_consent events carry a confirmation_id. POST it to /api/genie/consent with decision approve, decline or cancel. High-value approvals need another approve with acknowledge_total_paise. GET /api/genie/state recovers the current prompt. Use "I prefer spicy" for explicit preference storage. GET /api/genie/preferences and DELETE /api/genie/preferences/{id} manage preferences.

For free accounts only, GENIE_PROVIDER=free enables the optional Gemini OpenAI-compatible endpoint (GENIE_MODEL defaults to gemini-3.1-flash-lite, GEMINI_API_KEY) and optional Groq fallback (GROQ_API_KEY). Keep credentials in process environment only. No account quota or billing status is detectable here. Transport retries apply to model calls only.

Run python -m evals.run --genie against the local FakeLLM on port 18767. A scripted user selects a dish and sends consent for orderable scenarios. This is an integration exercise, not a model benchmark.

## Measured evaluations

The optional eval-token budget was added after the measured Gemini run at `6115e30`. We did not rerun that evaluation for this change.

Both the sample intents and multi-turn scripts were used during development. Neither is a held-out test. Raw traces are Git-ignored. Use the tables below and the [local rerun instructions](#local-setup-and-evaluation). For a configured real-provider server, the commands are `python -m evals.run --real` and `python -m evals.multiturn --real`. See the [Gemini runbook](RUNBOOK_GEMINI.md) before using provider quota.

### Final local Gemini run — 26 December 2026

At `6115e30`, `gemini-3.1-flash-lite` completed **40/40 supplied sample intents** in one local run. The 40 intents contain 13 distinct request texts. We used these examples during development and scored them with our own labels and database auditor, so this was not a held-out test.

| Metric | Measured at `6115e30` |
|---|---|
| Successful outcomes | 17/17 orders, 16/16 refusals, 7/7 clarifications |
| Constraint violations / preference misses | 0 / 0 |
| End-to-end latency | p50 14.8 s, p95 41.9 s |
| MCP calls | 154 total, 3.85 per intent |
| Provider requests | 89 requests, 73 answers, 16 Gemini timeouts, 0 fallbacks |
| Tokens | 184,304 input + 2,197 output = 186,501 total. Thinking tokens unreported. |
| Equivalent paid-price estimate | USD 0.04937 |
| Actual spend | Rs 0 on the free tier, without a billing lookup |

Sample report identifier: `real-20261226T091700649896Z`.

### Multi-turn results

| Separate multi-turn check | Commit | Result |
|---|---|---|
| FakeLLM scripts in `tests/test_multiturn.py`, run within pytest | `c3f8719` | 14/14 |
| Final real Gemini run, reported separately | `6115e30` | 12/14 |

Two Gemini scripts failed at `6115e30`.

- **ordinal** — The menu contained duplicate dish names. After “add the second one”, Genie asked “Which menu do you mean?” and added nothing.
- **combined** — The script was written for FakeLLM, which adds nothing on the first turn. Gemini had already added a dish from one restaurant. When the user asked to “add D0618” from another restaurant, Genie left it out and reached the step limit. It asked a general question instead of explaining the restaurant conflict. The later order contained only the previewed dish the user approved.

### Historical Gemini run — `7e45591`

On 25 December 2026, Gemini 3.1 Flash-Lite completed **40/40** in one local run at commit `7e45591`. We scored the 40 supplied sample intents with our own labels and database auditor. These results do not measure the organizer's hidden tests or guarantee the same result on another run.

| Metric | Measured at `7e45591` |
|---|---|
| Successful outcomes | 17/17 orders, 16/16 refusals, 7/7 clarifications |
| Constraint violations / preference misses | 0 / 0 |
| MCP calls | 154 total, 3.85 per intent |
| End-to-end latency | p50 7,001.98 ms, p95 31,686.42 ms |
| Provider requests | 78 Gemini attempts, 73 answers, 5 timeouts, 0 fallbacks |
| Tokens | 184,298 input + 2,177 output = 186,475 total. Thinking tokens unreported. |
| Actual spend | Rs 0 on the free tier, without a billing lookup |
| Equivalent paid-price estimate | USD 0.04934 at [standard text pricing](https://ai.google.dev/gemini-api/docs/pricing#gemini-3.1-flash-lite) |

Earlier full runs scored **33/40** at `5232b87`, **39/40** at `a1e4d91` and **38/40** at `3de5106`. In the 33/40 run, intents 13 and 27 requested dessert under Rs 150. The search and retry used `max_price_paise=150` (Rs 1.50) and returned no eligible restaurants. Commit `a89ea2d` made the customer's rupee limit authoritative for both searches and documented paise in the tool schema. The 40/40 run sent `15000` paise for both intents and both passed.

[Evaluation notes](evals/SUMMARY.md) explain scoring and cost assumptions.


## Supported Hinglish phrases

- `300 ke andar`, `300 tak` and `300 ke tak` set a ₹300 cap. Substitute a whole rupee amount.
- `kam teekha` and `kam spicy` mean less spicy. `bina X` excludes X, for example `bina moongphali` excludes peanuts.
- For a single cart item, `isko ek kar do` sets quantity to one and `isko do kar do` sets it to two. English “do” alone has no quantity meaning.
- For a pending decision, send exactly `haan` or `haan ji` to approve, or `nahi` to decline. Case and surrounding whitespace are ignored. Questions such as `haan?` do nothing. Above ₹2,000 the second step still requires confirmation of the exact total.

These are specific shortcuts. Other Hinglish wording may be misunderstood.
