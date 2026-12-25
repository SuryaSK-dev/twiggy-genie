# Checkout and lifecycle regression map

All paths below are relative to `tests/`. Use the seeded test database on local port 55439.

| Scenario | Tests | Evidence |
|---|---|---|
| No preview | test_orders.py::test_changed | An empty or unissued confirmation ID fails. |
| Expired confirmation | test_orders.py::test_placement, test_mcp.py::test_checkout | The expiry boundary and an expired MCP request both fail. |
| Previously consumed ID | test_orders.py::test_placement, test_mcp.py::test_checkout | A retry returns the original result, even after expiry. |
| Cart changed after preview | test_orders.py::test_changed, test_orders.py::test_double_preview | Old versions cannot authorize a new order. |
| Another user's ID | test_tracking.py::test_lifecycle, test_mcp.py::test_checkout | Foreign confirmations fail and foreign orders look absent. |
| Concurrent placement | test_tracking.py::test_concurrent, test_mcp.py::test_checkout | Concurrent requests return the same order and persist a single order and line. |
| Above Rs 2,000 | test_orders.py::test_placement, test_mcp.py::test_checkout | Missing, incorrect and rupee-valued acknowledgements fail. The exact paise amount is stored. |
| Restaurant closed | test_tracking.py::test_revalidate_catalogue, test_mcp.py::test_policy | Add, preview and placement recheck availability. |
| Full lifecycle | test_tracking.py::test_lifecycle | The injected clock visits every status and both sides of each boundary. |
| Cancellation window | test_tracking.py::test_lifecycle | Cancellation succeeds at 359 seconds, fails at 360 seconds and remains idempotent after cancellation. |
