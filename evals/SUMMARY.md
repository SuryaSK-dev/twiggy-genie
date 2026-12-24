# Local evaluation summary format

Start local Uvicorn on 127.0.0.1:18767 with the seeded test DB at 127.0.0.1:55439. Run `python -m evals.run`. Per-run JSON and Markdown stay under ignored results/. Each run creates fresh local evaluation accounts and simulated orders.
The reference agent receives text and profile only. It uses scripted rules, simulated approval and zero model calls. No claim of human consent. Missing budgets use Rs 500 capped by official max_total. Unavailable exact requests count as refusal. Ambiguity and the missing named restaurant require clarification. Light has no nutrition field.
Audit joins items to current catalogue rows, assuming a stable catalogue during each run. Profile limits and named restaurants come from the case. Real non-order actions require structured outcome events and a fresh account with no cart edits. A verified alternative is accepted only when the official ZIP permits it. Free-form replies without an outcome or approved order are incomplete.

Start a fresh real run for the new scoring format. Resume only within that format. The summary separates order, refusal and clarification success. MCP calls count tool invocations including validation and placement. Provider requests include retries. Fallbacks count Groq answers after Gemini attempts in the same round. Token totals use provider-reported usage, with missing usage marked unmeasured. Real cost is unmeasured. The scripted modes have zero model spend. Latency includes account creation and MCP setup, excluding audit. Percentiles use nearest rank.

Success X/40, violations N, mean calls C, latency p50 L ms, p95 H ms, cost USD D

|ID|Action|Success|Violations|Calls|Latency ms|USD|
|---|---|---|---|---|---|---|
