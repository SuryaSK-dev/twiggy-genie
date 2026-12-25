import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db import engine
from app.main import app
from app.policy import ALLERGENS
from app.seed import Dish, catalogue


def test_source():
    restaurants, dishes = catalogue()
    assert sum(r["suspicious_description"] for r in restaurants) == 8
    assert sum(d["spice_level"] == 0 for d in dishes) == 430
    assert sum(d["allergens"] == [] for d in dishes) == 875
    assert dishes[0]["price_paise"] == 34300


def test_missing_allergens():
    _, dishes = catalogue()
    row = dishes[0]
    row["price"] = row.pop("price_paise") // 100
    del row["allergens"]
    for invalid in [row, dict(row, allergens=None), dict(row, allergens="")]:
        with pytest.raises(ValidationError):
            Dish.model_validate(invalid)


def test_health():
    assert TestClient(app).get("/health").json() == {"status": "ok"}


def test_seeded():
    with engine.connect() as c:
        assert c.scalar(text("select count(*) from restaurants")) == 120
        assert c.scalar(text("select count(*) from dishes")) == 3000
        assert c.scalar(text("SELECT count(DISTINCT city) FROM restaurants")) == 6
        assert not c.scalar(text("SELECT count(*) FROM dishes WHERE allergens IS NULL"))
        assert (
            set(c.scalars(text("SELECT DISTINCT unnest(allergens) FROM dishes")))
            <= ALLERGENS
        )
        assert (
            c.scalar(text("select price_paise from dishes where id='D0001'")) == 34300
        )


def test_cart_constraints():
    with engine.connect() as c:
        user = c.scalar(
            text("insert into users(is_eval_user) values(true) returning id")
        )
        create = text(
            "insert into carts(user_id,restaurant_id) values(:user,'R001') returning id"
        )
        cart = c.scalar(create, {"user": user})
        with pytest.raises(IntegrityError), c.begin_nested():
            c.execute(create, {"user": user})
        with pytest.raises(IntegrityError), c.begin_nested():
            c.execute(
                text(
                    "insert into cart_items(cart_id,restaurant_id,dish_id,quantity) values(:cart,'R001','D0026',1)"
                ),
                {"cart": cart},
            )
        c.execute(
            text(
                "update carts set status='CHECKED_OUT' where id=:cart and user_id=:user"
            ),
            {"cart": cart, "user": user},
        )
        assert c.scalar(create, {"user": user}) != cart
