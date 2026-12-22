from alembic import context

from app.db import connect

with connect() as connection:
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()
