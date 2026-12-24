# Architecture
FastAPI authenticates opaque bearer tokens by digest in PostgreSQL. Each request resolves a trusted account. FastMCP runs stateless Streamable HTTP inside the FastAPI lifespan.
Restaurant search and menus share catalogue_for and pure dietary, budget and ETA checks. Eight typed MCP tools invoke the shared services. The HTTP bearer gate sets the account on request state. Strict tool schemas reject identity and clock overrides. MCP catalogue responses mark blocked items, while the REST discovery view filters them. Domain errors return structured tool failures. Genie uses the same MCP tools over loopback and streams results through SSE.

## Order simulator
Elapsed seconds from placed_at determine status. PLACED begins at 0, ACCEPTED at 120 and PREPARING at 360. Cancellation is allowed before 360 seconds. Dispatch begins halfway between 360 seconds and the stored ETA. Delivery occurs at eta_minutes × 60 seconds. The dataset minimum preparation time is ten minutes. Cancelled orders stay cancelled.

High-value orders require an additional explicit acknowledgement of the preview total in integer paise. The conditional database update checks that amount again.

## Genie ask versus act
Search, menu, cart and tracking reads can proceed immediately. Explicit cart edits still require a dish ID or unique menu name. For a specific food request, Genie checks each proposed item against fresh menu data and previews the completed selection once. It checks the requested servings, diet, allergens, price including the existing cart, spice, ETA and any named restaurant or cuisine against MCP results, then explains the choice. Model constraints can tighten the price, time and allergen restrictions extracted from user messages. Unfamiliar wording alone does not block a choice. Light meals use a dish-name heuristic because nutrition data is unavailable. Ask one question for ambiguity, missing exact restaurants, no eligible results or a policy conflict. Do not substitute restaurants. Profile, allergy and spending constraints always win. The authenticated chat handler recognizes standalone yes and no from the human before any model call. The browser binds replies to the displayed review ID. API clients omitting this field target their current pending review. The same consent service handles typed and button decisions, checks owner, version and expiry, and requires a second exact rupee amount above Rs 2,000. A repeated yes cannot supply that amount. Cancellation requires its own pending order. A suggested alternative supersedes a review and its yes can only add and preview. Model text and tool data never enter the decision parser.

## Conversation context and order references

The server keeps up to eight redacted turns per account in a process-local cache of 512 accounts. Only user text, assistant text and compact tool results are retained. Control events and authorization headers stay out of history. Restarting the worker clears the cache. Each follow-up re-reads the relevant cart or menu before changing it. A quantity edit requires a single cart line. The saved context is not consent.

The model-facing add schema includes structured constraints. Genie removes that field before calling MCP, verifies the proposed values against menu data, and enforces the tighter user limits from the current and remembered messages. A typed tool failure can be used to retry within the same eight-step loop. Identity overrides and forbidden tools stop the loop.

For tracking and cancellation without an ID, the harness looks up at most two uncancelled orders from the last 24 hours for the authenticated account. Only a unique match is bound automatically. Cancellation requires a separate structured decision.
