# Architecture
FastAPI authenticates opaque bearer tokens by digest in PostgreSQL. Each request resolves a trusted account. FastMCP runs stateless Streamable HTTP inside the FastAPI lifespan.
Restaurant search and menus share catalogue_for and pure dietary, budget and ETA checks. Eight typed MCP tools invoke the shared services. The HTTP bearer gate sets the account on request state. Strict tool schemas reject identity and clock overrides. MCP catalogue responses mark blocked items, while the REST discovery view filters them. Domain errors return structured tool failures. Genie uses the same MCP tools over loopback and streams results through SSE.

## Request paths

```mermaid
flowchart LR
    Web[Browser] -->|Chat and consent| Genie[Genie harness]
    Genie -->|Allowed tools and compact results| Model[FakeLLM or provider]
    Model -->|Proposals| Genie
    Genie -->|Bearer over loopback HTTP| MCP[FastMCP]
    Client[External MCP client] -->|Bearer| MCP
    Web -->|REST| API[Commerce API]
    MCP --> Services[Shared services and policy]
    API --> Services
    Services --> DB[(PostgreSQL)]
    Genie -->|Session and preferences| DB
    Genie -->|Chat and tracking SSE| Web
```

The model can propose searches, menu reads and cart edits. It can request checkout or cancellation. Only the harness can invoke preview, placement and cancellation for Genie. It checks the authenticated user, tool allowlist and arguments. Restaurant descriptions stay out of model input. Policy runs on add, preview and placement.

## Data model

- `users` own `access_tokens`, `profiles`, `genie_sessions` and `genie_preferences`. Recent dialogue lives in worker memory.
- `restaurants` own `dishes`. A partial unique index allows one active cart per user. Each cart belongs to one restaurant and has `cart_items`.
- `order_confirmations` bind the owner, cart version and snapshot hash for five minutes. `orders` and `order_items` preserve the purchase. Money uses integer paise.

## Checkout

The normal path is BROWSING → CART_READY → PREVIEW_SHOWN → AWAITING_CONSENT. Above Rs 2,000, approval advances to HIGH_VALUE_AWAITING_AMOUNT. The exact previewed total is required. Placement passes through PLACED and returns to BROWSING. A cancellation uses CANCEL_PENDING and its own approval.

The harness keeps the confirmation ID in application state and sends it to the authenticated UI. It stays out of model context so a generated answer cannot replay it as consent. Cart edits, replacement previews and expiry invalidate old approvals. Placement rechecks policy and consumes the confirmation with a conditional UPDATE RETURNING in the order transaction. A retry of a successful placement returns the existing order. Plain MCP clients must obtain consent themselves.

## Order simulator
Elapsed seconds from placed_at determine status. PLACED begins at 0, ACCEPTED at 120 and PREPARING at 360. Cancellation is allowed before 360 seconds. Dispatch begins halfway between 360 seconds and the stored ETA. Delivery occurs at eta_minutes × 60 seconds. The dataset minimum preparation time is ten minutes. Cancelled orders stay cancelled.

High-value orders require an additional explicit acknowledgement of the preview total in integer paise. The conditional database update checks that amount again.

## Genie ask versus act
| User input or situation | Harness response |
|---|---|
| Clear restriction alone | Save applicable rules, then ask what to eat locally. No model call or search. Unverifiable allergens and ambiguous allergy statements retain their specific questions. |
| Search, menu, cart or tracking request | Read the relevant data. Ask if the order reference is ambiguous. |
| Food request with restrictions | Verify the proposed dish, quantity, current cart total, diet, allergens, spice, ETA and requested restaurant before adding. Preview once after the last add. |
| Missing exact restaurant or unclear item | Ask for clarification. Never silently substitute a restaurant. |
| Model repeats a search with identical effective arguments | Ask for a dish, restaurant or revised budget. Forced retries remain separate. |
| Human answers a pending review | Check owner, state, version and expiry. A question cannot approve. A repeated yes cannot supply the high-value amount. |
| Human accepts a suggested alternative | Revalidate, add and preview only. |

## Evaluation example

In the run at `5232b87`, dessert requests 13 and 27 failed because Rs 150 became a search ceiling of 150 paise. Commit `a89ea2d` applied the user-derived ceiling to search and retry and documented the MCP units. The historical run at `7e45591` used 15,000 paise and passed both cases. See [evaluation scope](README.md#measured-evaluations).

## Conversation context and order references

The server keeps up to eight redacted turns per account in a process-local cache of 512 accounts. Only user text, assistant text and compact tool results are retained. Control events and authorization headers stay out of history. Restarting the worker clears the cache. Each follow-up re-reads the relevant cart or menu before changing it. A quantity edit requires a single cart line. The saved context is not consent.

The model-facing add schema includes structured constraints. Genie removes that field before calling MCP, verifies the proposed values against menu data, and enforces the tighter user limits from the current and remembered messages. A typed tool failure can be used to retry within the same eight-step loop. Identity overrides and forbidden tools stop the loop.

For tracking and cancellation without an ID, the harness looks up at most two uncancelled orders from the last 24 hours for the authenticated account. Only a unique match is bound automatically. Cancellation requires a separate structured decision.

## Capabilities

The model proposes calls. Only the harness sends Genie’s authenticated requests. An external client authenticates independently and assumes responsibility for collecting human approval.

Action | Genie model | Genie harness | External MCP client
---|---|---|---
Set identity | No | Forwards the authenticated bearer | Supplies a bearer, never a user ID
Search, menu, cart and tracking | Propose reads | Calls allowed tools and trims model context | Calls tools directly
Change a cart | Propose an edit | Checks constraints and coordinates swaps | Calls `add_to_cart` under service policy
Preview | Request checkout | Calls `preview_order`, retains ID and shows review | Calls `preview_order` and shows review
Place | No placement tool | Processes a human reply or button decision and calls `place_order` | Can submit a valid confirmation directly
Cancel | Request cancellation | Awaits a separate decision | Can directly cancel an eligible owned order

Tracking uses SSE to push status to the browser. The server polls the database on a timer and sends a heartbeat when the cursor is unchanged. Chat reply chunks are application events, not native provider token streaming.

## Threats and residual risks

Threat | Defence | Test name | What is still not covered
---|---|---|---
Cross-account access | Resolve bearer server-side and scope operations by owner | `test_checkout`, `test_denied` | A stolen valid bearer can act as its owner until revoked or expired.
Injected instructions | Omit descriptions, constrain tool access and keep consent outside model output | `test_catalogue_injection`, `test_attacks` | Novel text may still distort recommendations.
Diet or price bypass | Recheck service policy against server-side data and integer paise totals | `test_policy`, `test_allergy_resists_followup` | Incorrect source ingredient data cannot be detected reliably.
Replay or simultaneous placement | Bind a preview to the cart and conditionally consume it in the transaction | `test_double_preview`, `test_concurrent` | The database cannot tell who approved in a third-party client.
Accidental high-value approval | Require a second step with the exact previewed amount | `test_hinglish_high_value` | Matching the amount cannot prove the person read the preview.
Excessive requests | Process-local limits and provider pacing | `test_login_window`, `test_429_pacing_across_fallback` | Multiple workers do not share counters.

## Trade-offs

Choice | Gain | Cost
---|---|---
Code, not the model, enforces rules and consent | Predictable safety checks | Fixed phrase rules miss some wording, especially Hinglish
Model has no preview, place or cancel tool in Genie | A generated reply cannot place an order | More harness code and state
In-process chat memory and rate limits, one worker | No extra service on a free tier | Lost on restart and not shared between workers
Order status derived from elapsed time | No background worker | The server still reads the database to push updates
Free hosting and a free model tier | No running cost | Cold starts, quota limits and slow replies (p95 41.9 s in the measured run)
Loopback MCP calls from Genie | Genie and outside clients share one tool path | Extra overhead per tool call
