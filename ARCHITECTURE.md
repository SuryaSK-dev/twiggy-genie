# Architecture
FastAPI authenticates opaque bearer tokens by digest in PostgreSQL. Each request resolves a trusted account. FastMCP runs stateless Streamable HTTP inside the FastAPI lifespan.
Restaurant search and menus share catalogue_for and pure dietary, budget and ETA checks. The spike exposes only a connectivity probe. Transactional checkout, agent and streaming are pending.

## Order simulator (proposed rules)
The service uses elapsed seconds from placed_at. PLACED starts at 0, ACCEPTED at 60, PREPARING at 180, OUT_FOR_DELIVERY at 900 and DELIVERED at 1800. These fixed demo offsets are independent of the catalogue ETA. Cancellation is allowed strictly before PREPARING. An earlier cancellation remains CANCELLED. The dataset specifies no cancellation window.
