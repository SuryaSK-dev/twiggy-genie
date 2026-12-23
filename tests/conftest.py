import pytest
from sqlalchemy import text

from app.db import connect


@pytest.fixture
def buyer():
    with connect() as c, c.begin():
        uid = c.scalar(
            text("INSERT INTO users(is_eval_user) VALUES(true) RETURNING id")
        )
        c.execute(
            text("""INSERT INTO profiles(user_id,diet,allergens,city,latitude,longitude,budget_paise)
        VALUES(:u,'veg','{}','Bengaluru',12.9680135,77.587095,500000)"""),
            {"u": uid},
        )
    yield uid
    with connect() as c, c.begin():
        for sql in [
            "order_items WHERE order_id IN (SELECT id FROM orders WHERE user_id=:u)",
            "orders",
            "order_confirmations",
            "cart_items WHERE cart_id IN (SELECT id FROM carts WHERE user_id=:u)",
            "carts",
            "profiles",
            "users WHERE id=:u",
        ]:
            c.execute(
                text(
                    "DELETE FROM "
                    + sql
                    + ("" if "WHERE" in sql else " WHERE user_id=:u")
                ),
                {"u": uid},
            )
