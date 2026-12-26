import socket
import time
from threading import Thread

import httpx
import pytest
import uvicorn
from sqlalchemy import text

from app.auth import digest
from app.db import connect, engine
from app.main import app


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


@pytest.fixture(scope="session")
def host():
    assert engine.url.host == "127.0.0.1" and engine.url.port == 55439
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=10)


@pytest.fixture
def account(host):
    ids = []

    def new(**changes):
        profile = {
            "city": "Bengaluru",
            "diet": "veg",
            "allergens": [],
            "budget": 5000,
            **changes,
        }
        response = httpx.post(host + "/api/eval/token", json=profile)
        response.raise_for_status()
        value = response.json()["token"]
        with connect() as c:
            ids.append(
                c.scalar(
                    text("SELECT user_id FROM access_tokens WHERE token_hash=:h"),
                    {"h": digest(value)},
                )
            )
        return value, ids[-1]

    yield new
    with connect() as c, c.begin():
        for uid in ids:
            for sql in [
                "order_items WHERE order_id IN (SELECT id FROM orders WHERE user_id=:u)",
                "orders",
                "order_confirmations",
                "cart_items WHERE cart_id IN (SELECT id FROM carts WHERE user_id=:u)",
                "carts",
                "access_tokens",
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


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def reset_rate_limits():
    from app import auth

    auth._eval_hits.clear()
    auth._login_hits.clear()
