from alembic import op

revision = "002"
down_revision = "001"


def upgrade() -> None:
    # The catalogue vocabulary is closed. A customer's allergy list is open.
    op.execute(
        "ALTER TABLE profiles ALTER COLUMN allergens TYPE text[] USING allergens::text[]"
    )
    op.execute(
        "ALTER TABLE profiles ADD CONSTRAINT profile_allergens_valid CHECK(array_position(allergens,NULL) IS NULL AND NOT (''=ANY(allergens)))"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE profiles DROP CONSTRAINT profile_allergens_valid")
    op.execute(
        "ALTER TABLE profiles ALTER COLUMN allergens TYPE allergen_list USING allergens::allergen_list"
    )
