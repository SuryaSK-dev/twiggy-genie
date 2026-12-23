# Local evaluation summary format

Start local Uvicorn on 127.0.0.1:18767 with the seeded test DB at 127.0.0.1:55439. Run `python -m evals.run`. Per-run JSON and Markdown stay under ignored results/. Each run creates fresh local evaluation accounts and simulated orders.
The reference agent receives text and profile only. It uses scripted rules, simulated approval and zero model calls. No claim of human consent. Missing budgets use Rs 500 capped by official max_total. Unavailable exact requests count as refusal. Ambiguity and the missing named restaurant require clarification. Light has no nutrition field.
Audit joins items to current catalogue rows, assuming a stable catalogue during each run. Profile limits and named restaurants come from the case. Non-order actions rely on the agent's action class plus database checks. Latency includes account creation and MCP setup, excluding audit. Percentiles use nearest rank.

Success X/40, violations N, mean calls C, latency p50 L ms, p95 H ms, cost USD D

|ID|Action|Success|Violations|Calls|Latency ms|USD|
|---|---|---|---|---|---|---|
