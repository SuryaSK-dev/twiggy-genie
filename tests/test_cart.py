import pytest

from app.cart import add_to_cart, clear_cart, remove_item, update_quantity, view_cart
from app.domain import DomainError


def test_edit(buyer):
    first = add_to_cart(buyer, "D0618")
    assert first["total_paise"] == 27200
    changed = update_quantity(buyer, "D0618", 2)
    assert (
        changed["version"] == first["version"] + 1 and changed["total_paise"] == 54400
    )
    for dish, q, code in [
        ("D0001", 1, "RESTAURANT_MISMATCH"),
        ("D0618", 20, "BUDGET_EXCEEDED"),
        ("D0618", 0, "INVALID_INPUT"),
    ]:
        with pytest.raises(DomainError, match=code):
            add_to_cart(buyer, dish, q)
        assert view_cart(buyer) == changed
    assert not remove_item(buyer, "D0618")["items"]
    assert add_to_cart(buyer, "D0618")["cart_id"] != first["cart_id"]
    assert not clear_cart(buyer)["items"]
