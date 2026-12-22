# Twiggy Genie
Local development only. Python 3.12, PostgreSQL 16. Install requirements.txt, set DATABASE_URL (postgresql+psycopg), and put the verified ZIP in data/raw/twiggy_genie_v1.zip per DATASET.md.
Run alembic upgrade head, python -m app.seed, then uvicorn app.main:app. Use a dedicated seeded test database for python -m pytest.
POST /api/eval/token with {"diet":"veg","city":"Bengaluru","allergens":[],"budget":500}. Send the returned token as Authorization: Bearer <token> to /api/restaurants or MCP Inspector at http://127.0.0.1:8000/mcp (Streamable HTTP). Only check_connection is exposed through MCP. No live URL or agent evals yet.
