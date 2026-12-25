"""Carry a chat budget until the order's first cart line exists."""

from alembic import op

revision = "006"
down_revision = "005"


def upgrade() -> None:
    op.execute("""ALTER TABLE genie_sessions ADD COLUMN order_limit_paise bigint
        CHECK (order_limit_paise >= 0)""")


def downgrade() -> None:
    raise NotImplementedError("Forward-only migration")
