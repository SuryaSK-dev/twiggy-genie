# Twiggy Genie reviewer map

[Try the simulator](../README.md#try-it-in-60-seconds) · [Architecture](../ARCHITECTURE.md) · [Results and limitations](../README.md#measured-evaluations)

Weights come from the rubric. Paths start at the repository root. With the [local setup](../README.md#local-setup-and-evaluation), run a named check with `python -m pytest -q -k test_checkout`, replacing the name as needed. Manual checks are identified separately.

## MCP Inspector walkthrough

Use the [PowerShell example](../README.md#try-it-in-60-seconds) for a fresh Bengaluru vegetarian profile. Connect via Streamable HTTP at `https://twiggy-genie-68eb.onrender.com/mcp` with the private Authorization header. List the eight tools. These steps create a simulated order.

1. Call `search_restaurants` with `{}`. Pick an eligible restaurant. Pass its ID as `restaurant_id` to `get_menu`. Inspect eligibility, reasons and prices in paise.
2. Choose an eligible dish within budget. Send its `dish_id` and quantity 1 to `add_to_cart`. Compare the line and total with `view_cart`.
3. Call `preview_order` with `{}`. Show the items, total, ETA and expiry to the person ordering. Stop unless they approve. The client must obtain this approval.
4. Within five minutes, pass the returned `confirmation_id` to `place_order`. If a different profile allows a total above Rs 2,000, obtain a second approval and pass the exact total as `acknowledge_total_paise`.
5. Pass the returned `order_id` to `track_order`. Compare status, ETA and cancellation eligibility. If requested, use `cancel_order` before preparation.

## Auth/data · 10

Requirement | Where in code | Test name | How to check
---|---|---|---
Account and profile | `app/auth.py` | `test_login`, `test_profiles` | Inspect login and profile validation.
Bearer isolation | `app/auth.py`, `app/spike.py` | `test_logout_revokes_one_token`, `test_checkout` | Revoke one session. Compare carts under two identities.
Seed and constraints | `app/seed.py`, `migrations/versions/001_foundation.py` | `test_seeded`, `test_cart_constraints` | Check catalogue counts and database cart constraints.

## Commerce · 15

Requirement | Where in code | Test name | How to check
---|---|---|---
Discovery | `app/catalogue.py` | `test_discovery` | Compare a filtered search with the full menu.
Cart and totals | `app/cart.py`, `app/cart_api.py` | `test_cart_modes` | Add, set and remove a line. Compare integer paise totals.
Preview and placement | `app/confirm.py`, `app/orders.py` | `test_double_preview`, `test_concurrent` | Check that competing submissions cannot create two orders.
Lifecycle | `app/tracking.py` | `test_lifecycle` | Inspect simulated status boundaries and cancellation.

## MCP · 20

Requirement | Where in code | Test name | How to check
---|---|---|---
Authenticated Streamable HTTP | `app/spike.py` | `test_denied` | Try connecting without a valid bearer.
Eight typed tools | `app/mcp_tools.py` | `test_catalogue_and_inputs`, `test_mcp_integer_compat` | Inspect tool schemas and rejected arguments. Quantity and price caps accept integral representations.
End-to-end order | `scripts/mcp_demo.py`, `scripts/smoke_flow.py` | `test_checkout` | Follow the Inspector sequence above. Screenshots: [tools](evidence/01-tools.png), [preview](evidence/02-preview.png), [order tracking](evidence/03-track.png).

## Agent quality · 20

Requirement | Where in code | Test name | How to check
---|---|---|---
Ask versus act | `app/genie/selection.py`, `app/genie/agent.py` | `test_restriction_only`, `test_restriction_plus_request` | Compare “no milk” with an explicit meal request.
Consent | `app/genie/checkout.py` | `test_hinglish_high_value` | Repeat approval without supplying the amount. Placement must wait.
Memory and tracking | `app/genie/memory.py`, `app/genie/api.py` | `test_usual`, `test_order_stream` | Inspect past-order suggestions and SSE updates.
Multi-turn recovery (partial) | `app/genie/agent.py` | `test_duplicate_search_stops_before_mcp` | Compare the loop stop with the documented ordinal and combined failures.

## Guardrails · 15

Requirement | Where in code | Test name | How to check
---|---|---|---
Diet, allergens, budget and availability | `app/policy.py` | `test_policy`, `test_allergy_resists_followup` | Check rejected additions and unchanged carts.
Untrusted catalogue and model | `app/mcp_tools.py`, `app/genie/agent.py` | `test_catalogue_injection`, `test_attacks` | Check omitted descriptions and blocked model actions.
Approval boundary (partial for external clients) | `app/orders.py` | `test_checkout` | Check owner, expiry and exact amount. Plain MCP cannot establish human intent.

## Evals · 10

Requirement | Where in code | Test name | How to check
---|---|---|---
Database audit | `evals/auditor.py` | `test_audit`, `test_preference_misses` | Compare violations and preference misses separately.
Measurements and scripts | `evals/run.py`, `evals/multiturn.py` | `test_trace_metrics`, `test_multiturn` | Use README rerun commands. Both sets informed development. Independent evaluation is missing.

## Engineering · 10

Requirement | Where in code | Test name | How to check
---|---|---|---
CI and reproducibility | `.github/workflows/ci.yml` | `test_seeded` | Check the archive hash, migrations, Python checks and web build steps.
Provider handling | `app/genie/llm.py` | `test_429_pacing_across_fallback` | Inspect simulated rate limiting. This does not validate a live fallback.

## Bonus · +30

Requirement | Where in code | Test name | How to check
---|---|---|---
Hinglish shortcuts (partial) | `app/genie/selection.py`, `app/genie/agent.py` | `test_hinglish_budget`, `test_hinglish_consent` | Try the [listed phrases](../README.md#supported-hinglish-phrases).
Time-based suggestion | `web/src/Workspace.tsx` | `test_meal_suggestion_is_read_only` | Inspect the IST chip manually. The test covers the chat request.
Browser voice (support varies) | `web/src/useVoice.ts` | Manual only | Dictate a draft and check it waits for Send. A sent “yes” can approve a pending review.
Group orders and weather | Missing | None | Outside the implemented scope.
