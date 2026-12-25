import json
from pathlib import Path

import pytest
from sqlalchemy import text

from app.db import connect
from app.genie.agent import turn
from app.genie.checkout import request
from app.genie.llm import FakeLLM, Proposal
from app.genie.selection import selection

CASES = json.loads(Path("evals/intents.json").read_text())


@pytest.mark.anyio
@pytest.mark.parametrize(
    "number,rid,did,reason",
    [
        (1, "R025", "D0618", "spice 4/5"),
        (2, "R002", "D0030", "Jain-friendly"),
        (9, "R009", "D0201", "no listed gluten"),
        (13, "R007", "D0153", "Desserts"),
        (4, "R009", "D0201", None),
        (6, "R007", "D0153", None),
        (11, "R005", "D0101", None),
    ],
)
async def test_selection(host, account, monkeypatch, number, rid, did, reason):
    monkeypatch.setenv("GENIE_MCP_BASE", host)
    case = CASES[number - 1]
    credential, uid = account(
        **{k: case[k] for k in ("city", "diet", "allergens", "budget")}
    )
    fake = FakeLLM(
        Proposal("search_restaurants"),
        Proposal("get_menu", {"restaurant_id": rid}),
        Proposal("add_to_cart", {"dish_id": did, "constraints": {"servings": 1}}),
    )
    events = [e async for e in turn(uid, credential, case["text"], fake, request, [])]
    assert not any(k == "error" for k, v in events)
    replies = [v["text"] for k, v in events if k == "token"]
    with connect() as c:
        items = c.execute(
            text(
                "SELECT dish_id,quantity FROM cart_items i JOIN carts a ON a.id=i.cart_id WHERE a.user_id=:u"
            ),
            {"u": uid},
        ).all()
        assert not c.scalar(
            text("SELECT count(*) FROM orders WHERE user_id=:u"), {"u": uid}
        )
    if reason:
        assert did in fake.contexts[-1]
        assert items == [(did, 1)]
        (cart,) = [v for k, v in events if k == "cart_update"]
        assert cart["items"][0]["name"] in replies[-1] and reason in replies[-1]
    else:
        assert not items and replies[-1].endswith("?")
        assert not any(k == "cart_update" for k, v in events)


def test_constraints():
    meal = {
        "name": "Kadai Paneer",
        "eligible": True,
        "veg_type": "veg",
        "jain_friendly": False,
        "allergens": [],
        "price_paise": 27200,
        "spice_level": 4,
        "eta_minutes": 27,
    }
    restaurant = {"name": "Kitchen", "cuisine": "North Indian"}
    msg = CASES[0]["text"]
    assert selection(msg, meal, restaurant, 1, 0)
    for phrase in ("no dessert", "without dessert", "no desserts"):
        assert selection(phrase, meal, restaurant, 1, 0)
        assert not selection(phrase, meal, {"cuisine": "Desserts"}, 1, 0)
    for change in [
        {"eligible": False},
        {"allergens": ["peanut"]},
        {"veg_type": "nonveg"},
        {"price_paise": 30100},
        {"spice_level": 3},
        {"eta_minutes": 31},
        {"name": "[untrusted text removed]"},
    ]:
        assert not selection(msg, meal | change, restaurant, 1, 0)
    assert not selection(msg, meal, restaurant, 1, 3000)
    assert not selection(msg, meal, restaurant, 2, 0)
    assert not selection("order Chinese food", meal, restaurant, 1, 0)
    assert not selection("order vegan spicy food", meal, restaurant, 1, 0)
    assert not selection(CASES[5]["text"], meal, restaurant, 1, 0)
    assert selection(
        "order North Indian food for two under 600", meal, restaurant, 2, 0
    )
    assert not selection(
        "order North Indian food for two under 500", meal, restaurant, 2, 0
    )


def test_compact_context():
    from app.genie.context import compact

    item = {
        "id": "D0001",
        "name": "Paneer",
        "price_paise": 9000,
        "veg_type": "veg",
        "spice_level": 2,
        "eta_minutes": 13,
        "eligible": False,
        "allergens": ["dairy", "soy"],
        "rating": 4.5,
    }
    best = item | {"id": "D0002", "eligible": True}
    raw = {"dishes": [item] * 60 + [best]}
    view = compact(raw)
    assert len(json.dumps(view)) <= 3600
    assert view["dishes"][0] == [
        "D0002",
        "Paneer",
        9000,
        "veg",
        2,
        13,
        True,
        "dairy,soy",
    ]
    assert len(raw["dishes"]) == 61 and raw["dishes"][0]["rating"] == 4.5
    restaurant = {
        "id": "R001",
        "name": "Kitchen",
        "eligible": True,
        "min_eta_minutes": 13,
        "cuisine": "Chinese",
        "matching_dishes": [item, best],
    }
    search = compact(
        {"restaurants": [restaurant | {"eligible": False, "id": "R002"}, restaurant]}
    )
    assert search["restaurants"][0]["id"] == "R001"
    assert search["restaurants"][0]["matching_dishes"][0] == view["dishes"][0]


@pytest.mark.anyio
async def test_rejected_selection(host, account, monkeypatch, caplog):
    monkeypatch.setenv("GENIE_MCP_BASE", host)
    credential, uid = account()
    fake = FakeLLM(
        Proposal("get_menu", {"restaurant_id": "R025"}),
        Proposal("add_to_cart", {"dish_id": "D0618", "constraints": {"servings": 1}}),
    )
    with caplog.at_level("INFO", logger="app.genie.agent"):
        events = [
            e
            async for e in turn(
                uid,
                credential,
                # Keep at least one 22-minute dish eligible so the model can
                # propose D0618 (27 minutes) and exercise the rejection path.
                "order something spicy within 23 minutes",
                fake,
                request,
                [],
            )
        ]
    assert dict(events)["selection_rejected_reason"] == {
        "reason": "MAX_ETA",
        "dish_id": "D0618",
    }
    assert "selection_rejected_reason=MAX_ETA" in caplog.text
    assert "cart_update" not in dict(events)
    assert len(dict(events[0:2])["tool_result"]["data"]["dishes"]) == 25
    assert "dish_columns" in fake.contexts[-1]
