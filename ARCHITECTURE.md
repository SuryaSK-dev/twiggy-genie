# Architecture
FastAPI authenticates opaque bearer tokens by digest in PostgreSQL. Each request resolves a trusted account. FastMCP runs stateless Streamable HTTP inside the FastAPI lifespan.
Restaurant search and menus share catalogue_for and pure dietary, budget and ETA checks. Eight typed MCP tools invoke the shared services. The HTTP bearer gate sets the account on request state. Strict tool schemas reject identity and clock overrides. MCP catalogue responses mark blocked items, while the REST discovery view filters them. Domain errors return structured tool failures. The agent and streaming remain pending.

## Order simulator
Elapsed seconds from placed_at determine status. PLACED begins at 0, ACCEPTED at 120 and PREPARING at 360. Cancellation is allowed before 360 seconds. Dispatch begins halfway between 360 seconds and the stored ETA. Delivery occurs at eta_minutes × 60 seconds. The dataset minimum preparation time is ten minutes. Cancelled orders stay cancelled.

High-value orders require an additional explicit acknowledgement of the preview total in integer paise. The conditional database update checks that amount again.

## Genie ask versus act
Search, menu, cart and tracking reads can proceed immediately. Adding requires an explicit add command with a dish ID or a unique eligible name in the current menu context. Use explicit numeric quantities. Ask one question for ambiguity, missing exact restaurants, no eligible results or a policy conflict. Do not substitute restaurants. Profile, allergy and spending constraints always win. Checkout and cancellation require a separate authenticated structured decision. Free text cannot approve them.
