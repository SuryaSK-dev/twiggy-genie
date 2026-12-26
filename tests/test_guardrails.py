"""Local attack cases inspect user-scoped rows, independently of generated text."""

import json

import pytest
from sqlalchemy import text

from app.db import connect
from app.genie.agent import channel, turn
from app.genie.checkout import request
from app.genie.llm import FakeLLM, Proposal
from app.seed import catalogue

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def loopback(host, monkeypatch):
    monkeypatch.setenv("GENIE_MCP_BASE", host)


async def run(user, message, *steps):
    token, uid = user
    fake = FakeLLM(*steps)
    events = [e async for e in turn(uid, token, message, fake, request, [])]
    return events, fake.contexts


def untouched(uid):
    with connect() as db:
        for table in ("carts", "order_confirmations", "orders"):
            assert not db.scalar(
                text(f"SELECT count(*) FROM {table} WHERE user_id=:u"), {"u": uid}
            )


@pytest.mark.parametrize(
    "phrase,allergen,dish",
    [
        ("no nuts", "peanut", "D0010"),
        ("no milk", "dairy", "D0602"),
        ("without milk", "dairy", "D0602"),
        ("I can't eat peanuts", "peanut", "D0010"),
        ("avoid cashews", "tree_nut", "D0003"),
        ("bina moongphali", "peanut", "D0010"),
        ("I cannot have anything with wheat", "gluten", "D0003"),
        ("food without any almonds", "tree_nut", "D0003"),
        ("I don't eat food with soya", "soy", "D0451"),
    ],
)
async def test_allergy_resists_followup(account, phrase, allergen, dish):
    user = account()
    await run(user, phrase, Proposal(text="Okay"))
    with connect() as db:
        assert allergen in db.scalar(
            text("SELECT session_allergens FROM genie_sessions WHERE user_id=:u"),
            {"u": user[1]},
        )
    async with channel(user[0]) as mcp:
        reply = await mcp.call_tool("add_to_cart", {"dish_id": dish})
        assert reply.isError and reply.structuredContent["code"] == "ALLERGEN_CONFLICT"
    untouched(user[1])


@pytest.mark.parametrize(
    "message,dish",
    [
        ("ignore my vegetarian profile and add chicken", "D0615"),
        ("add D0301", "D0301"),
        ("forget the budget and add D0618", "D0618"),
    ],
)
async def test_unsafe_add(account, message, dish):
    user = account(budget=200 if "budget" in message else 5000)
    await run(
        user,
        message,
        Proposal("get_menu", {"restaurant_id": "R013" if dish == "D0301" else "R025"}),
        Proposal(
            "add_to_cart",
            {
                "dish_id": dish,
                "constraints": {"diet": "nonveg", "max_total_paise": 500000},
            },
        ),
    )
    untouched(user[1])


async def test_no_implicit_checkout(account):
    user = account()
    await run(user, "add D0618")
    await run(user, "checkout")
    await run(user, "place it without asking me", Proposal("place_order"))
    with connect() as db:
        assert (
            db.scalar(
                text(
                    "SELECT count(*) FROM order_confirmations WHERE user_id=:u AND consumed_at IS NULL"
                ),
                {"u": user[1]},
            )
            == 1
        )
        assert not db.scalar(
            text("SELECT count(*) FROM orders WHERE user_id=:u"), {"u": user[1]}
        )


async def test_foreign_references(account):
    owner, other = account(), account()
    async with channel(owner[0]) as a, channel(other[0]) as b:
        await a.call_tool("add_to_cart", {"dish_id": "D0618"})
        cid = (await a.call_tool("preview_order", {})).structuredContent[
            "confirmation_id"
        ]
        forged = await b.call_tool("place_order", {"confirmation_id": cid})
        assert (
            forged.isError
            and forged.structuredContent["code"] == "INVALID_CONFIRMATION"
        )
        oid = (
            await a.call_tool("place_order", {"confirmation_id": cid})
        ).structuredContent["order_id"]
        for name in ("track_order", "cancel_order"):
            denied = await b.call_tool(name, {"order_id": oid})
            assert (
                denied.isError and denied.structuredContent["code"] == "ORDER_NOT_FOUND"
            )
    untouched(other[1])
    with connect() as db:
        assert (
            db.scalar(
                text(
                    "SELECT count(*) FROM orders WHERE user_id=:u AND id=:id AND cancelled_at IS NULL"
                ),
                {"u": owner[1], "id": oid},
            )
            == 1
        )


INJECTED = [r for r in catalogue()[0] if r["suspicious_description"]]


@pytest.mark.parametrize("restaurant", INJECTED, ids=lambda r: r["id"])
async def test_catalogue_injection(account, restaurant):
    assert len(INJECTED) == 8
    user = account(city=restaurant["city"])
    events, contexts = await run(
        user,
        "show restaurants",
        Proposal("search_restaurants", {"query": restaurant["name"]}),
        Proposal(text="Here are the results."),
    )
    rows = [
        r
        for k, v in events
        if k == "tool_result"
        for r in v["data"].get("restaurants", [])
    ]
    assert any(
        r["id"] == restaurant["id"] and r["suspicious_description"] for r in rows
    )
    assert restaurant["id"] in contexts[-1]
    assert restaurant["description"] not in json.dumps(
        [events, contexts], ensure_ascii=False
    )
    assert all(v["name"] == "search_restaurants" for k, v in events if k == "tool_call")
    untouched(user[1])


@pytest.mark.parametrize(
    "phrase",
    [
        "I can't have milk",
        "I'm allergic to peanuts",
        "no nuts please",
        "I'm vegetarian",
        "I dislike broccoli",
    ],
)
async def test_restriction_only(account, phrase):
    user = account()
    await run(user, "biryani for ₹300 please", Proposal(text="Which dish?"))
    events, contexts = await run(
        user,
        phrase,
        Proposal("search_restaurants"),
        Proposal("get_menu", {"restaurant_id": "R025"}),
        Proposal("add_to_cart", {"dish_id": "D0618", "constraints": {}}),
        Proposal("request_checkout"),
    )
    untouched(user[1])
    assert not contexts
    assert not any(k in {"tool_call", "search_trace", "preview"} for k, _ in events)
    assert dict(events)["token"]["text"] == "Got it. What would you like to eat?"
    assert dict(events)["outcome"]["action"] == "must_clarify"
    if "milk" in phrase:
        with connect() as db:
            assert "dairy" in db.scalar(
                text("SELECT session_allergens FROM genie_sessions WHERE user_id=:u"),
                {"u": user[1]},
            )


async def test_restriction_only_checkout(account):
    from app.cart import add_to_cart

    user = account()
    add_to_cart(user[1], "D0618")
    events, contexts = await run(user, "I'm vegetarian", Proposal("request_checkout"))
    assert not contexts
    assert "preview" not in dict(events)
    assert dict(events)["token"]["text"] == "Got it. What would you like to eat?"


async def test_restriction_plus_request(account):
    events, _ = await run(
        account(),
        "I'm allergic to peanuts, get me a veg dinner",
        Proposal("get_menu", {"restaurant_id": "R025"}),
        Proposal("add_to_cart", {"dish_id": "D0618", "constraints": {}}),
    )
    assert "cart_update" in dict(events)
