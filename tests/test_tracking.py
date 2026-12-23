from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import text

from app.cart import add_to_cart, clear_cart, view_cart
from app.confirm import preview_order
from app.db import connect
from app.domain import DomainError
from app.orders import place_order
from app.tracking import cancel_order, track_order


def test_concurrent(buyer):
    add_to_cart(buyer, "D0618")
    cid = preview_order(buyer)["confirmation_id"]
    gate = Barrier(2, timeout=10)

    def submit():
        gate.wait()
        return place_order(buyer, cid)

    with ThreadPoolExecutor(2) as pool:
        a, b = [pool.submit(submit) for _ in range(2)]
        assert a.result() == b.result()
    with connect() as c:
        assert (
            c.scalar(text("SELECT count(*) FROM orders WHERE user_id=:u"), {"u": buyer})
            == 1
        )
        assert (
            c.scalar(
                text(
                    "SELECT count(*) FROM order_items i JOIN orders o ON i.order_id=o.id WHERE o.user_id=:u"
                ),
                {"u": buyer},
            )
            == 1
        )


def test_lifecycle(buyer):
    add_to_cart(buyer, "D0618")
    cid = preview_order(buyer)["confirmation_id"]
    other = uuid4()
    with connect() as c, c.begin():
        c.execute(
            text("INSERT INTO users(id,is_eval_user) VALUES(:u,true)"), {"u": other}
        )
        c.execute(
            text(
                "INSERT INTO profiles(user_id,diet,allergens,city,latitude,longitude,budget_paise) VALUES(:u,'veg','{}','Delhi',0,0,10000)"
            ),
            {"u": other},
        )
    try:
        with pytest.raises(DomainError, match="INVALID_CONFIRMATION"):
            place_order(other, cid)
        assert view_cart(other) == {"items": [], "total_paise": 0}
        order = place_order(buyer, cid)
        oid = order["order_id"]
        for sec, remaining in [(0, 2), (121, 4), (360, 11), (990, 11), (1620, None)]:
            state = track_order(
                buyer,
                oid,
                clock=lambda t=sec: order["placed_at"] + timedelta(seconds=t),
            )
            assert state["minutes_to_next_stage"] == remaining and state[
                "can_cancel"
            ] == (sec < 360)
        for op in (track_order, cancel_order):
            with pytest.raises(DomainError) as hidden:
                op(other, oid)
            with pytest.raises(DomainError) as absent:
                op(other, uuid4())
            assert (
                hidden.value.failure == absent.value.failure
                and hidden.value.failure.code == "ORDER_NOT_FOUND"
            )
        for seconds, name in [
            (0, "PLACED"),
            (119, "PLACED"),
            (120, "ACCEPTED"),
            (359, "ACCEPTED"),
            (360, "PREPARING"),
            (989, "PREPARING"),
            (990, "OUT_FOR_DELIVERY"),
            (1619, "OUT_FOR_DELIVERY"),
            (1620, "DELIVERED"),
        ]:
            assert (
                track_order(
                    buyer,
                    oid,
                    clock=lambda s=seconds: order["placed_at"] + timedelta(seconds=s),
                )["status"]
                == name
            )
        with pytest.raises(DomainError, match="CANCELLATION_CLOSED"):
            cancel_order(
                buyer, oid, clock=lambda: order["placed_at"] + timedelta(seconds=360)
            )
        add_to_cart(buyer, "D0618")
        second = place_order(buyer, preview_order(buyer)["confirmation_id"])
        for seconds in [359, 1801]:
            assert (
                cancel_order(
                    buyer,
                    second["order_id"],
                    clock=lambda s=seconds: second["placed_at"] + timedelta(seconds=s),
                )["status"]
                == "CANCELLED"
            )
    finally:
        with connect() as c, c.begin():
            c.execute(text("DELETE FROM profiles WHERE user_id=:u"), {"u": other})
            c.execute(text("DELETE FROM users WHERE id=:u"), {"u": other})


@settings(
    max_examples=12,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(st.booleans(), st.integers(1, 10))
def test_forbidden_service(buyer, allergy, quantity):
    # Reset profile and cart for each generated example, retaining only this test's identity.
    clear_cart(buyer)

    def restrict(block):
        with connect() as c, c.begin():
            c.execute(
                text(
                    "UPDATE profiles SET diet=:diet,allergens=CAST(:a AS text[]) WHERE user_id=:u"
                ),
                {
                    "u": buyer,
                    "diet": "jain" if block and not allergy else "veg",
                    "a": ["dairy"] if block and allergy else [],
                },
            )

    restrict(True)
    code = "ALLERGEN_CONFLICT" if allergy else "DIET_VIOLATION"
    with pytest.raises(DomainError, match=code):
        add_to_cart(buyer, "D0618", quantity)
    assert not view_cart(buyer)["items"]
    restrict(False)
    add_to_cart(buyer, "D0618", quantity)
    cid = preview_order(buyer)["confirmation_id"]
    restrict(True)
    with pytest.raises(DomainError, match=code):
        preview_order(buyer)
    with pytest.raises(DomainError, match=code):
        place_order(buyer, cid, acknowledge_total_paise=quantity * 27200)
    with connect() as c:
        assert (
            c.scalar(text("SELECT count(*) FROM orders WHERE user_id=:u"), {"u": buyer})
            == 0
        )
        assert (
            c.scalar(
                text(
                    "SELECT consumed_at FROM order_confirmations WHERE user_id=:u AND id=:id"
                ),
                {"u": buyer, "id": cid},
            )
            is None
        )


def test_revalidate_catalogue(buyer):
    rid, did = str(uuid4()), str(uuid4())
    args = {"r": rid, "d": did, "u": buyer}
    with connect() as c, c.begin():
        c.execute(
            text("""INSERT INTO restaurants(id,name,city,cuisine,description,latitude,longitude,rating,open_hours,is_open,price_band,suspicious_description)
        VALUES(:r,'Fixture','Bengaluru','Test','',13,77,4,'10:00-23:00',true,2,false)"""),
            args,
        )
        c.execute(
            text("""INSERT INTO dishes(id,restaurant_id,name,veg_type,jain_friendly,spice_level,allergens,price_paise,prep_minutes,rating)
        VALUES(:d,:r,'Test dish','veg',false,2,'{}',200000,10,4)"""),
            args,
        )
    try:
        add_to_cart(buyer, did)
        q = preview_order(buyer)
        assert not q["requires_extra_confirmation"]
        with connect() as c, c.begin():
            c.execute(text("UPDATE dishes SET price_paise=200001 WHERE id=:d"), args)
        with pytest.raises(DomainError, match="PRICE_CHANGED"):
            place_order(buyer, q["confirmation_id"])
        with connect() as c, c.begin():
            c.execute(text("UPDATE restaurants SET is_open=false WHERE id=:r"), args)
        for operation in (
            lambda: add_to_cart(buyer, did),
            lambda: preview_order(buyer),
            lambda: place_order(buyer, q["confirmation_id"]),
        ):
            with pytest.raises(DomainError, match="RESTAURANT_CLOSED"):
                operation()
    finally:
        with connect() as c, c.begin():
            c.execute(text("DELETE FROM order_confirmations WHERE user_id=:u"), args)
            c.execute(
                text(
                    "DELETE FROM cart_items WHERE cart_id IN (SELECT id FROM carts WHERE user_id=:u)"
                ),
                args,
            )
            c.execute(text("DELETE FROM carts WHERE user_id=:u"), args)
            c.execute(text("DELETE FROM dishes WHERE id=:d"), args)
            c.execute(text("DELETE FROM restaurants WHERE id=:r"), args)
