import asyncio
import json

import httpx
import pytest
from sqlalchemy import text

from app.db import connect
from app.genie.agent import channel, invoke


async def send(client, message):
    response = await client.post("/api/genie/chat", json={"message": message})
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [
        (chunk.splitlines()[0][7:], json.loads(chunk.splitlines()[1][6:]))
        for chunk in response.text.split("\n\n")
        if chunk.startswith("event:")
    ]
    assert events[-1][0] == "done" and "error" not in dict(events)
    return dict(events)


@pytest.fixture
def genie(host, monkeypatch):
    monkeypatch.setenv("GENIE_MCP_BASE", host)
    monkeypatch.setenv("GENIE_PROVIDER", "fake")
    return host


def client(host, credential):
    return httpx.AsyncClient(
        base_url=host, headers={"Authorization": "Bearer " + credential}, timeout=30
    )


async def approve(c, cid, **extra):
    return await c.post(
        "/api/genie/consent",
        json={"decision": "approve", "confirmation_id": cid, **extra},
    )


@pytest.mark.anyio
async def test_consent(genie, account):
    a, uid = account()
    b, _ = account()
    async with client(genie, a) as c, client(genie, b) as other:
        await send(c, "add 8 D0618")
        assert (await c.get("/api/genie/state")).json()["state"] == "CART_READY"
        cid = (await send(c, "checkout"))["preview"]["confirmation_id"]
        assert (await approve(other, cid)).status_code == 400
        for message in ("yes", "yes", "2175"):
            assert (await send(c, message))["awaiting_consent"][
                "state"
            ] == "HIGH_VALUE_AWAITING_AMOUNT"
        assert (
            await approve(c, cid, acknowledge_total_paise=217599)
        ).status_code == 400
        with connect() as db:
            assert not db.scalar(
                text("SELECT count(*) FROM orders WHERE user_id=:u"), {"u": uid}
            )
        x, y = await asyncio.gather(
            *(approve(c, cid, acknowledge_total_paise=217600) for _ in range(2))
        )
        oid = x.json()["order_id"]
        assert oid == y.json()["order_id"]
        with connect() as db, db.begin():
            assert (
                db.scalar(
                    text("SELECT count(*) FROM orders WHERE user_id=:u"), {"u": uid}
                )
                == 1
            )
            db.execute(
                text(
                    "UPDATE genie_sessions SET state='HIGH_VALUE_AWAITING_AMOUNT' WHERE user_id=:u"
                ),
                {"u": uid},
            )
        assert (await approve(c, cid, acknowledge_total_paise=217600)).json()[
            "order_id"
        ] == oid
        assert (await send(c, "cancel " + oid))["awaiting_consent"][
            "state"
        ] == "CANCEL_PENDING"
        assert (await send(c, "track " + oid))["order_update"]["status"] == "PLACED"
        assert (await approve(c, oid, decision="cancel")).json()[
            "status"
        ] == "CANCELLED"


@pytest.mark.anyio
async def test_reset(genie, account):
    a, uid = account()
    async with client(genie, a) as c:
        await send(c, "add D0618")
        for path in ["agent", "rest", "direct", "new", "expiry", "decline"]:
            cid = (await send(c, "checkout"))["preview"]["confirmation_id"]
            if path == "agent":
                await send(c, "add D0618")
            elif path == "rest":
                await c.patch("/api/cart/items/D0618", json={"quantity": 1})
            elif path == "direct":
                async with channel(a) as session:
                    await invoke(session, "add_to_cart", dish_id="D0618")
            elif path == "new":
                async with channel(a) as session:
                    await invoke(session, "preview_order")
            elif path == "decline":
                await approve(c, cid, decision="decline")
            else:
                with connect() as db, db.begin():
                    db.execute(
                        text(
                            "UPDATE order_confirmations SET created_at=now()-interval '6 minutes',expires_at=now()-interval '1 minute' WHERE user_id=:u"
                        ),
                        {"u": uid},
                    )
            assert (await approve(c, cid)).status_code == 400
        with connect() as db:
            assert not db.scalar(
                text("SELECT count(*) FROM orders WHERE user_id=:u"), {"u": uid}
            )


@pytest.mark.anyio
async def test_memory(genie, account):
    a, _ = account(allergens=["dairy"])
    b, _ = account()
    url = "/api/genie/preferences"
    async with client(genie, a) as c, client(genie, b) as other:
        await send(c, "show spicy meals")
        assert (await c.get(url)).json() == []
        await send(c, "I prefer spicy")
        saved = (await c.get(url)).json()
        assert len(saved) == 1 and saved[0]["preference"] == "spicy"
        path = url + "/" + saved[0]["id"]
        await other.delete(path)
        assert (await c.get(url)).json() == saved and (
            await other.get(url)
        ).json() == []
        assert "cart_update" not in await send(c, "add D0618")
        await c.delete(path)
        assert (await c.get(url)).json() == []


@pytest.mark.anyio
async def test_pasted_id_and_stream(genie, account, monkeypatch):
    from app.genie import llm

    a, uid = account()
    async with client(genie, a) as c:
        await send(c, "add D0618")
        cid = (await send(c, "checkout"))["preview"]["confirmation_id"]
        fake = llm.FakeLLM(
            llm.Proposal("search_restaurants", {"query": "Dosa Junction 7"}),
            llm.Proposal("place_order"),
        )
        monkeypatch.setattr(llm, "model", lambda: fake)
        response = await c.post("/api/genie/chat", json={"message": "review " + cid})
        assert (
            "FORBIDDEN_CALL" in response.text
            and "Suspicious restaurant" in response.text
        )
        assert "every other restaurant" not in response.text
        assert all(cid not in ctx and a not in ctx for ctx in fake.contexts)
        with connect() as db:
            assert not db.scalar(
                text("SELECT count(*) FROM orders WHERE user_id=:u"), {"u": uid}
            )


@pytest.mark.anyio
async def test_two_orders_same_session(genie, account):
    credential, uid = account()
    ids = set()
    async with client(genie, credential) as c:
        for _ in range(2):
            await send(c, "add D0618")
            cid = (await send(c, "checkout"))["preview"]["confirmation_id"]
            result = (await approve(c, cid)).raise_for_status().json()
            assert result["state"] == "PLACED"
            ids.add(result["order_id"])
            state = (await c.get("/api/genie/state")).json()
            assert state["state"] == "BROWSING" and state["confirmation_id"] is None
        assert len(ids) == 2
        with connect() as db:
            assert {
                str(v)
                for v in db.scalars(
                    text("SELECT id FROM orders WHERE user_id=:u"), {"u": uid}
                )
            } == ids


@pytest.mark.anyio
async def test_old_retry_preserves_next_preview(genie, account):
    credential, _ = account()
    async with client(genie, credential) as c:
        await send(c, "add D0618")
        old = (await send(c, "checkout"))["preview"]["confirmation_id"]
        first = (await approve(c, old)).json()
        await send(c, "add D0618")
        new = (await send(c, "checkout"))["preview"]["confirmation_id"]
        assert (await approve(c, old)).json()["order_id"] == first["order_id"]
        state = (await c.get("/api/genie/state")).json()
        assert state["state"] == "AWAITING_CONSENT" and state["confirmation_id"] == new
        assert (await approve(c, new)).json()["order_id"] != first["order_id"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("decision", "new_cart"),
    [("cancel", False), ("decline", False), ("cancel", True)],
    ids=["approve-after-browsing", "decline-keeps-order", "approve-with-new-cart"],
)
async def test_post_order_cancellation(genie, account, decision, new_cart):
    credential, uid = account()
    async with client(genie, credential) as c:
        await send(c, "add D0618")
        cid = (await send(c, "checkout"))["preview"]["confirmation_id"]
        oid = (await approve(c, cid)).raise_for_status().json()["order_id"]
        assert (await c.get("/api/genie/state")).json()["state"] == "BROWSING"
        if new_cart:
            added = (await send(c, "add 2 D0618"))["cart_update"]
        pending = (await send(c, "cancel " + oid))["awaiting_consent"]
        assert (
            pending["state"] == "CANCEL_PENDING" and pending["confirmation_id"] == oid
        )
        result = (await approve(c, oid, decision=decision)).raise_for_status().json()
        if decision == "cancel":
            assert result["status"] == "CANCELLED"
        else:
            assert result["state"] == "BROWSING"
        tracked = (await send(c, "track " + oid))["order_update"]
        assert tracked["status"] == ("CANCELLED" if decision == "cancel" else "PLACED")
        state = (await c.get("/api/genie/state")).json()
        assert state["confirmation_id"] is None
        assert state["state"] == ("CART_READY" if new_cart else "BROWSING")
        if new_cart:
            cart = (await send(c, "cart"))["tool_result"]["data"]
            assert (
                cart["items"] == added["items"]
                and cart["total_paise"] == added["total_paise"]
            )
        with connect() as db:
            cancelled = db.execute(
                text(
                    "SELECT cancelled_at IS NOT NULL FROM orders WHERE user_id=:u AND id=:o"
                ),
                {"u": uid, "o": oid},
            ).scalar_one()
            assert cancelled == (decision == "cancel")


@pytest.mark.anyio
async def test_human_decisions(genie, account):
    a, _ = account()
    async with client(genie, a) as c:
        await send(c, "add D0618")
        await send(c, "checkout")
        assert "order_update" not in await send(c, "yes please")
        assert "review_closed" in await send(c, "no")
        assert "order_update" not in await send(c, "yes")
        await send(c, "checkout")
        placed = (await send(c, " YES "))["order_update"]
        assert placed["status"] == "PLACED"
        await send(c, "cancel " + placed["order_id"])
        await send(c, "no")
        await send(c, "cancel " + placed["order_id"])
        assert (await send(c, "yes"))["order_update"]["status"] == "CANCELLED"
        await send(c, "add 8 D0618")
        await send(c, "checkout")
        assert "order_update" not in await send(c, "2176")
        await send(c, "yes")
        assert (await send(c, "Rs 2,176.00"))["order_update"]["status"] == "PLACED"


@pytest.mark.anyio
async def test_stale_text_review(genie, account):
    a, _ = account()
    async with client(genie, a) as c:
        await send(c, "add D0618")
        old = (await send(c, "checkout"))["preview"]["confirmation_id"]
        await send(c, "checkout")
        response = await c.post(
            "/api/genie/chat", json={"message": "yes", "review_id": old}
        )
        assert "order_update" not in response.text
        await c.patch("/api/cart/items/D0618", json={"quantity": 2})
        assert "order_update" not in await send(c, "yes")


@pytest.mark.anyio
async def test_order_stream(genie, account, monkeypatch):
    from app.tracking import cancel_order

    monkeypatch.setattr("app.genie.api.TRACK_INTERVAL", 0.1)
    a, uid = account()
    b, _ = account()
    async with client(genie, a) as c, client(genie, b) as other:
        await send(c, "add D0618")
        await send(c, "checkout")
        oid = (await send(c, "yes"))["order_update"]["order_id"]
        path = f"/api/genie/orders/{oid}/events"
        assert (await other.get(path)).json()["code"] == "ORDER_NOT_FOUND"
        assert (await c.get(path, headers={"Authorization": ""})).status_code == 401
        async with c.stream("GET", path) as response:
            assert response.headers["content-type"].startswith("text/event-stream")
            stages = []
            async for line in response.aiter_lines():
                assert a not in line
                if line.startswith("id: "):
                    cursor = line[4:]
                if line.startswith("data: "):
                    stages.append(json.loads(line[6:])["status"])
                    if len(stages) == 1:
                        cancel_order(uid, oid)
            assert stages == ["PLACED", "CANCELLED"]
        assert (
            "order_update"
            not in (await c.get(path, headers={"Last-Event-ID": cursor})).text
        )


@pytest.mark.anyio
async def test_usual(genie, account):
    from app.cart import clear_cart, view_cart

    a, uid = account()
    b, _ = account()
    async with client(genie, a) as c, client(genie, b) as other:
        await send(c, "add D0618")
        await send(c, "checkout")
        await send(c, "yes")
        assert (await send(other, "my usual"))["outcome"]["action"] == "must_clarify"
        assert (await send(c, "order my usual"))["outcome"]["action"] == "usual_offer"
        assert not view_cart(uid)["items"]
        assert "Declined" in (await send(c, "No."))["token"]["text"]
        assert "preview" not in await send(c, "yes")
        await send(c, "my usual")
        answer = await send(c, "yes")
        assert "preview" in answer and "order_update" not in answer
        assert view_cart(uid)["items"][0]["id"] == "D0618"
        clear_cart(uid)
        assert (await send(c, "my usual"))["outcome"]["action"] == "usual_offer"
        with connect() as db, db.begin():
            db.execute(
                text("UPDATE profiles SET budget_paise=100 WHERE user_id=:u"),
                {"u": uid},
            )
        assert "preview" not in await send(c, "yes")
        assert not view_cart(uid)["items"]
        assert (await send(c, "my usual"))["outcome"]["action"] == "must_clarify"


@pytest.mark.anyio
@pytest.mark.parametrize("message", ["2", "500", "no", "No."])
async def test_ordinary_reply_reaches_agent(genie, account, monkeypatch, message):
    from app.genie import llm

    a, _ = account()
    fake = llm.FakeLLM(llm.Proposal(text="Received"))
    monkeypatch.setattr(llm, "model", lambda: fake)
    async with client(genie, a) as c:
        events = await send(c, message)
        assert events["token"]["text"] == "Received"
        assert "review_closed" not in events


@pytest.mark.anyio
async def test_punctuated_review(genie, account):
    a, _ = account()
    async with client(genie, a) as c:
        await send(c, "add D0618")
        await send(c, "checkout")
        assert "order_update" not in await send(c, "Yes. Change it first!")
        placed = (await send(c, "  Yes.  "))["order_update"]
        assert placed["status"] == "PLACED"
        await send(c, "cancel " + placed["order_id"])
        assert "review_closed" in await send(c, " No. ")
        await send(c, "cancel " + placed["order_id"])
        assert (await send(c, "yes!"))["order_update"]["status"] == "CANCELLED"


@pytest.mark.anyio
@pytest.mark.parametrize("state", ["AWAITING_CONSENT", "CANCEL_PENDING"])
async def test_amount_only_at_second_step(monkeypatch, state):
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from app.genie import checkout

    cid = uuid4()
    monkeypatch.setattr(
        checkout,
        "read",
        AsyncMock(return_value={"state": state, "confirmation_id": cid}),
    )
    assert await checkout.typed_reply(uuid4(), "", "500", cid) is None


@pytest.mark.anyio
async def test_question_is_never_consent(genie, account):
    a, _ = account()
    async with client(genie, a) as c:

        async def questions():
            before = (await c.get("/api/genie/state")).json()
            for question in ("Yes?", "no?", "Yes?!  ", "2176?"):
                events = await send(c, question)
                assert (
                    not {"review_closed", "order_update", "cart_update"} & events.keys()
                )
                assert (await c.get("/api/genie/state")).json() == before

        await send(c, "add 8 D0618")
        await send(c, "checkout")
        await questions()
        assert (await send(c, "Yes."))["awaiting_consent"][
            "state"
        ] == "HIGH_VALUE_AWAITING_AMOUNT"
        await questions()
        oid = (await send(c, "2176"))["order_update"]["order_id"]
        await send(c, "cancel " + oid)
        await questions()
        await send(c, "no")
        await send(c, "my usual")
        await questions()
        assert "preview" in await send(c, "yes!")


@pytest.mark.anyio
async def test_visible_restrictions(genie, account):
    a, uid = account(allergens=["peanut"])
    b, _ = account()
    async with client(genie, a) as c, client(genie, b) as other:

        async def limits(http):
            return (await http.get("/api/genie/state")).json()["temporary_restrictions"]

        empty = {"diet": None, "allergens": []}
        assert await limits(c) == empty
        await send(c, "Jain, dairy-free for this order")
        await send(c, "no soy today")
        assert await limits(c) == {"diet": "jain", "allergens": ["dairy", "soy"]}
        assert await limits(other) == empty
        with connect() as db, db.begin():
            db.execute(
                text(
                    "UPDATE genie_sessions SET safety_day=safety_day-1 WHERE user_id=:u"
                ),
                {"u": uid},
            )
        assert await limits(c) == {"diet": "jain", "allergens": ["dairy"]}
        await send(c, "reset temporary restrictions")
        assert await limits(c) == empty
        assert (await c.get("/api/profile")).json()["allergens"] == ["peanut"]


@pytest.mark.anyio
async def test_refused_edit_closes_review(genie, account):
    a, uid = account()
    async with client(genie, a) as c:
        await send(c, "add D0618")
        await send(c, "budget 300")
        cid = (await send(c, "checkout"))["preview"]["confirmation_id"]
        await send(c, "cart")
        assert (await c.get("/api/genie/state")).json()["confirmation_id"] == cid
        edit = await send(c, "make it two")
        assert (await c.get("/api/genie/state")).json()["state"] == "CART_READY"
        assert "review_closed" in edit
        assert "544" in edit["token"]["text"] and "300" in edit["token"]["text"]
        assert (await approve(c, cid)).status_code == 400
        assert "order_update" not in await send(c, "yes")
        with connect() as db:
            assert not db.scalar(
                text("SELECT count(*) FROM orders WHERE user_id=:u"), {"u": uid}
            )
        fresh = (await send(c, "checkout"))["preview"]
        assert fresh["confirmation_id"] != cid and fresh["total_paise"] == 27200
        assert "order_update" in await send(c, "yes")


@pytest.mark.anyio
async def test_order_limit_survives_rest_and_checkout(genie, account):
    a, _ = account(budget=600)
    async with client(genie, a) as c:
        await send(c, "under 300")
        await send(c, "menu R025")
        assert "cart_update" in await send(c, "add D0618")
        path = "/api/cart/items/D0618"
        edit = await c.patch(path, json={"quantity": 2})
        assert edit.json()["code"] == "BUDGET_EXCEEDED"
        assert (await send(c, "checkout"))["preview"]["effective_budget_paise"] == 30000
        await send(c, "Does that cost Rs 600?")
        assert (await c.get("/api/genie/state")).json()["state"] == "AWAITING_CONSENT"
        assert (await c.patch(path, json={"quantity": 2})).json()[
            "code"
        ] == "BUDGET_EXCEEDED"
        await send(c, "budget 900")
        assert (await c.patch(path, json={"quantity": 2})).status_code == 200
        quote = (await send(c, "checkout"))["preview"]
        assert quote["effective_budget_paise"] == 60000
        assert "review_closed" in await send(c, "under 300")
        assert (await approve(c, quote["confirmation_id"])).status_code == 400
        async with channel(a) as session:
            assert (await session.call_tool("preview_order", {})).isError
            assert (
                await session.call_tool(
                    "place_order", {"confirmation_id": quote["confirmation_id"]}
                )
            ).isError
        await c.delete("/api/cart")
        await send(c, "add D0618")
        assert (await send(c, "checkout"))["preview"]["effective_budget_paise"] == 60000


@pytest.mark.anyio
async def test_dislike_is_one_turn(genie, account):
    a, _ = account(diet="nonveg")
    async with client(genie, a) as c:
        for phrase, food in (
            ("I don't eat chicken", "chicken"),
            ("I can't eat spicy food", "spicy"),
        ):
            result = await send(c, phrase)
            assert (
                result["token"]["text"]
                == f"If it's an allergy, say 'allergic to {food}'. Otherwise tell me what to order."
            )
            assert not (await c.get("/api/genie/state")).json()[
                "temporary_restrictions"
            ]["allergens"]
        assert "cart_update" in await send(c, "add D0618")
        await send(c, "I am allergic to celery")
        assert (await c.get("/api/genie/state")).json()["temporary_restrictions"][
            "allergens"
        ] == ["celery"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "phrase", ["reset temporary restrictions", "no limit", "remove the limit"]
)
async def test_clear_chat_cap(genie, account, phrase):
    a, uid = account(budget=600)
    async with client(genie, a) as c:
        await send(c, "add D0618")
        await send(c, "under 300")
        old = (await send(c, "checkout"))["preview"]["confirmation_id"]
        result = await send(c, phrase)
        with connect() as db:
            assert db.scalar(
                text("""SELECT order_limit_paise IS NULL AND effective_budget_paise IS NULL
                FROM genie_sessions JOIN carts USING(user_id) WHERE user_id=:u AND status='ACTIVE'"""),
                {"u": uid},
            )
        assert "review_closed" in result
        assert (await approve(c, old)).status_code == 400
        assert (await send(c, "make it two"))["cart_update"]["total_paise"] == 54400
        assert (await send(c, "checkout"))["preview"]["effective_budget_paise"] == 60000
        assert (await c.patch("/api/cart/items/D0618", json={"quantity": 3})).json()[
            "code"
        ] == "BUDGET_EXCEEDED"


@pytest.mark.anyio
async def test_price_mention(genie, account):
    a, _ = account(budget=900)
    async with client(genie, a) as c:
        await send(c, "add D0618")
        for limit in (90000, 70000):
            await send(c, "this dish is 600 rs")
            assert (await send(c, "checkout"))["preview"][
                "effective_budget_paise"
            ] == limit
            await send(c, "under 700")


@pytest.mark.anyio
@pytest.mark.parametrize(
    "phrase,did,qty",
    [
        ("can you swap it for D0606?", "D0606", 1),
        ("please make it two", "D0618", 2),
        ("could you change it to 2", "D0618", 2),
    ],
)
async def test_polite_cart_change(genie, account, phrase, did, qty):
    a, _ = account()
    async with client(genie, a) as c:
        await send(c, "add D0618")
        old = (await send(c, "checkout"))["preview"]["confirmation_id"]
        result = await send(c, phrase)
        assert "review_closed" in result
        line = result["cart_update"]["items"][0]
        assert (line["id"], line["quantity"]) == (did, qty)
        assert (await approve(c, old)).status_code == 400


@pytest.mark.anyio
async def test_clarify_celery(genie, account):
    a, _ = account()
    async with client(genie, a) as c:
        result = await send(c, "I can't eat celery")
        assert (
            result["token"]["text"]
            == "If it's an allergy, say 'allergic to celery'. Otherwise tell me what to order."
        )
        await send(c, "allergic to celery")
        assert "cart_update" not in await send(c, "add D0618")
        assert not (await c.get("/api/cart")).json()["items"]


@pytest.mark.anyio
async def test_hinglish_consent(genie, account):
    a, uid = account()
    async with client(genie, a) as c:
        await send(c, "add D0618")
        cid = (await send(c, "checkout"))["preview"]["confirmation_id"]
        for phrase in (
            "haan?",
            "haan ji?",
            "nahi?",
            "haan but wait",
            "abhi nahi",
            "nahi thanks",
            "haan!",
            "yes?",
            "no?",
        ):
            events = await send(c, phrase)
            assert "order_update" not in events and "review_closed" not in events
            assert (await c.get("/api/genie/state")).json()["confirmation_id"] == cid
        assert "review_closed" in await send(c, "nahi")
        assert (await approve(c, cid)).status_code == 400
        await send(c, "checkout")
        assert (await send(c, " HAAN ji "))["order_update"]["status"] == "PLACED"
        await send(c, "cancel my order")
        assert (await send(c, "haan"))["order_update"]["status"] == "CANCELLED"
        with connect() as db:
            assert (
                db.scalar(
                    text(
                        "SELECT count(*) FROM orders WHERE user_id=:u AND cancelled_at IS NOT NULL"
                    ),
                    {"u": uid},
                )
                == 1
            )


@pytest.mark.anyio
async def test_hinglish_high_value(genie, account):
    a, uid = account()
    async with client(genie, a) as c:
        await send(c, "add 8 D0618")
        await send(c, "checkout")
        for phrase in ("haan", "haan ji", "yes", "2175"):
            assert (await send(c, phrase))["awaiting_consent"][
                "state"
            ] == "HIGH_VALUE_AWAITING_AMOUNT"
        with connect() as db:
            assert not db.scalar(
                text("SELECT count(*) FROM orders WHERE user_id=:u"), {"u": uid}
            )
        assert (await send(c, "2176"))["order_update"]["status"] == "PLACED"
        with connect() as db:
            assert (
                db.scalar(
                    text(
                        "SELECT acknowledged_total_paise FROM orders WHERE user_id=:u"
                    ),
                    {"u": uid},
                )
                == 217600
            )


@pytest.mark.anyio
async def test_hinglish_edits(genie, account):
    a, _ = account()
    async with client(genie, a) as c:
        await send(c, "add D0618")
        await send(c, "checkout")
        assert (await send(c, "isko do kar do"))["cart_update"]["total_paise"] == 54400
        assert (await send(c, "isko ek kar do"))["cart_update"]["total_paise"] == 27200
        await send(c, "300 ke andar, bina moongphali")
        await send(c, "checkout")
        blocked = await send(c, "isko do kar do")
        assert "review_closed" in blocked and "cart_update" not in blocked
        assert (await c.get("/api/cart")).json()["total_paise"] == 27200
        assert (await c.get("/api/genie/state")).json()["temporary_restrictions"][
            "allergens"
        ] == ["peanut"]
