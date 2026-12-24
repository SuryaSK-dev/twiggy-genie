"""Keep normalized safety limits without retaining chat messages."""

from alembic import op

revision = "005"
down_revision = "004"


def upgrade() -> None:
    op.execute("""ALTER TABLE genie_sessions
        ADD COLUMN turn_diet text NOT NULL DEFAULT 'nonveg' CHECK(turn_diet IN ('nonveg','veg','eggetarian','jain')),
        ADD COLUMN turn_allergens text[] NOT NULL DEFAULT '{}',
        ADD COLUMN session_allergens text[] NOT NULL DEFAULT '{}',
        ADD COLUMN today_allergens text[] NOT NULL DEFAULT '{}',
        ADD COLUMN safety_day date""")


def downgrade() -> None:
    op.execute("""ALTER TABLE genie_sessions DROP COLUMN safety_day,
        DROP COLUMN today_allergens, DROP COLUMN session_allergens,
        DROP COLUMN turn_allergens, DROP COLUMN turn_diet""")
