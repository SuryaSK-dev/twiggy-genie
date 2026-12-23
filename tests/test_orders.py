from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.cart import add_to_cart, view_cart
from app.confirm import preview_order
from app.db import connect
from app.domain import DomainError
from app.orders import place_order


def test_placement(buyer):
    add_to_cart(buyer, "D0618", 8)
    q = preview_order(buyer)
    cid = q["confirmation_id"]
    with pytest.raises(DomainError, match="CONFIRMATION_EXPIRED"):
        place_order(buyer, cid, clock=lambda: q["expires_at"])
    with pytest.raises(DomainError, match="HIGH_VALUE_CONFIRMATION_REQUIRED"):
        place_order(buyer, cid)
    with pytest.raises(DomainError, match="HIGH_VALUE_CONFIRMATION_REQUIRED") as wrong:
        place_order(buyer, cid, acknowledge_total_paise=217599)
    assert "acknowledge_total_paise=217600" in wrong.value.failure.suggested_next
    assert "Rs 2176.00" in wrong.value.failure.suggested_next
    result = place_order(buyer, cid, acknowledge_total_paise=217600)
    assert result["total_paise"] == 217600
    with connect() as c:
        assert (
            c.scalar(
                text("SELECT acknowledged_total_paise FROM orders WHERE user_id=:u"),
                {"u": buyer},
            )
            == 217600
        )
    assert not view_cart(buyer)["items"]
    assert (
        place_order(buyer, cid, clock=lambda: q["expires_at"] + timedelta(days=1))
        == result
    )


def test_changed(buyer):
    for invalid in ["", uuid4()]:
        with pytest.raises(DomainError, match="INVALID_CONFIRMATION"):
            place_order(buyer, invalid)
    add_to_cart(buyer, "D0618")
    cid = preview_order(buyer)["confirmation_id"]
    add_to_cart(buyer, "D0618")
    with pytest.raises(DomainError, match="CART_CHANGED"):
        place_order(buyer, cid)
    cid = preview_order(buyer)["confirmation_id"]
    with connect() as c, c.begin():
        c.execute(
            text("UPDATE profiles SET diet='jain' WHERE user_id=:u"), {"u": buyer}
        )
    with pytest.raises(DomainError, match="DIET_VIOLATION"):
        place_order(buyer, cid)
    with connect() as c:
        assert (
            c.scalar(text("SELECT count(*) FROM orders WHERE user_id=:u"), {"u": buyer})
            == 0
        )


def test_double_preview(buyer):
    add_to_cart(buyer, "D0618")
    a, b = [preview_order(buyer)["confirmation_id"] for _ in range(2)]
    assert a != b
    place_order(buyer, a)
    with pytest.raises(DomainError, match="CART_CHANGED"):
        place_order(buyer, b)
