# Local evaluation summary format

Start local Uvicorn on 127.0.0.1:18767 with the seeded test DB at 127.0.0.1:55439. Run `python -m evals.run`. Per-run JSON and Markdown stay under ignored results/. Each run creates fresh local evaluation accounts and simulated orders.
The reference agent receives text and profile only. It uses scripted rules, simulated approval and zero model calls. No claim of human consent. Missing budgets use Rs 500 capped by official max_total. Unavailable exact requests count as refusal. Ambiguity and the missing named restaurant require clarification. Light has no nutrition field.
Audit joins items to current catalogue rows, assuming a stable catalogue during each run. Profile limits and named restaurants come from the case. Real non-order actions require structured outcome events and a fresh account with no cart edits. A verified alternative is accepted only when the official ZIP permits it. Free-form replies without an outcome or approved order are incomplete.

Start a fresh real run for the new scoring format. Resume only within that format. The summary separates order, refusal and clarification success. MCP calls count tool invocations including validation and placement. Provider requests include retries. Fallbacks count Groq answers after Gemini attempts in the same round. Token totals use provider-reported usage, with missing usage marked unmeasured. The free-tier setup reports Rs 0 spent by configuration. It does not query billing. The separate paid estimate uses [Google's standard Gemini 3.1 Flash-Lite text rates](https://ai.google.dev/gemini-api/docs/pricing#gemini-3.1-flash-lite) of USD 0.25 per million input tokens and USD 1.50 per million output tokens including thinking. Unknown models, reported cache use or incomplete input/output splits make the estimate unmeasured. Scripted modes have zero model spend. Latency includes account creation and MCP setup, excluding audit. Percentiles use nearest rank.

Success X/40, violations N, mean calls C, latency p50 L ms, p95 H ms, tokens T, free_tier_spend_inr 0, paid_estimate_usd D

|ID|Action|Success|Violations|Preference misses|Rejections|MCP|Provider requests|Tokens|Fallbacks|Latency ms|USD|Paid estimate USD|
|---|---|---|---|---|---|---|---|---|---|---|---|---|

## Multi-turn regression suite

Run `python -m pytest -q tests/test_multiturn.py` with the local seeded database. The 14 scripted conversations use FakeLLM and a local HTTP server. The checks read active cart lines, order items, amounts, acknowledgements, cancellation and checkout state from PostgreSQL. The scripts use fixed menu IDs and simulated approvals. Report their pass count separately from the 40 sample intents.

For an already running local server on port 18767, use `python -m evals.multiturn`. The owner can opt into `python -m evals.multiturn --real` against a locally configured real provider. The runner checks the server mode before chat and creates new local evaluation accounts. Real-provider conversations can use quota.
