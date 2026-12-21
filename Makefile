up:
	docker compose up --build -d
test:
	docker compose exec api python -m pytest -q
check:
	docker compose exec api ruff check app tests migrations
	docker compose exec api mypy app

