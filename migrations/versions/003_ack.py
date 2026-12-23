from alembic import op

revision = "003"
down_revision = "002"


def upgrade() -> None:
    op.execute("ALTER TABLE orders ADD COLUMN acknowledged_total_paise bigint")


def downgrade() -> None:
    raise RuntimeError("Forward-only migration preserves acknowledgement evidence.")
