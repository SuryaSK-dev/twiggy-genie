from alembic import op

revision = "004"
down_revision = "003"


def upgrade() -> None:
    op.execute("""CREATE TABLE genie_sessions(
    user_id uuid PRIMARY KEY REFERENCES users ON DELETE CASCADE,
    state text NOT NULL CHECK(state IN ('BROWSING','CART_READY','PREVIEW_SHOWN','AWAITING_CONSENT','HIGH_VALUE_AWAITING_AMOUNT','PLACED','CANCEL_PENDING')),
    pending uuid, deadline timestamptz,
    tokens bigint NOT NULL DEFAULT 0);
    CREATE TABLE genie_preferences(
    user_id uuid REFERENCES users ON DELETE CASCADE,
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    preference text NOT NULL CHECK(length(preference) BETWEEN 1 AND 120),
    UNIQUE(user_id,preference))""")


def downgrade() -> None:
    raise RuntimeError("Forward only")
