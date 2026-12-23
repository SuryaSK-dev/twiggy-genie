from datetime import timedelta

import pytest
from sqlalchemy import text

from app.cart import add_to_cart
from app.confirm import digest, preview_order
from app.db import connect
from app.domain import DomainError
from app.policy import now_ist


def test_preview(buyer):
    with pytest.raises(DomainError, match="EMPTY_CART"):
        preview_order(buyer)
    add_to_cart(buyer, "D0618", 8)
    now = now_ist()
    quote = preview_order(buyer, clock=lambda: now)
    assert quote["expires_at"] == now + timedelta(minutes=5)
    assert quote["requires_extra_confirmation"]
    with connect() as c:
        row = (
            c.execute(
                text("SELECT * FROM order_confirmations WHERE user_id=:u AND id=:id"),
                {"u": buyer, "id": quote["confirmation_id"]},
            )
            .mappings()
            .one()
        )
        assert row["cart_version"] == quote["version"]
        assert row["snapshot_hash"] == digest(row["snapshot"])
        assert row["consumed_at"] is None
    with connect() as c, c.begin():
        c.execute(
            text("UPDATE profiles SET allergens=ARRAY['dairy'] WHERE user_id=:u"),
            {"u": buyer},
        )
    with pytest.raises(DomainError, match="ALLERGEN_CONFLICT"):
        preview_order(buyer)
