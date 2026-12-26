import json

import pytest

from app.genie.agent import turn
from app.genie.checkout import request
from app.genie.llm import FakeLLM, Proposal
from app.mcp_tools import Search


@pytest.fixture
def chat(host, monkeypatch):
    monkeypatch.setenv("GENIE_MCP_BASE", host)

    async def run(user, message, *steps):
        token, uid = user
        model = FakeLLM(*steps)
        events = [e async for e in turn(uid, token, message, model, request, [])]
        return events, model

    return run


@pytest.mark.anyio
@pytest.mark.parametrize(
    "city,query,price", [("Bengaluru", "jain", 150), ("Delhi", "", 99999)]
)
async def test_search_price(chat, account, city, query, price):
    events, _ = await chat(
        account(city=city, budget=150, allergens=["tree_nut"]),
        "a dessert under 150",
        Proposal("search_restaurants", {"query": query, "max_price_paise": price}),
    )
    searches = [e for k, e in events if k == "search_trace"]
    assert [e["arguments"]["max_price_paise"] for e in searches] == [15000] * (
        2 if query else 1
    )
    assert searches[-1]["eligible"] > 0


def test_public_units():
    field = Search.model_json_schema()["properties"]["max_price_paise"]
    assert "15000" in field.get("description", "")


@pytest.mark.anyio
@pytest.mark.parametrize(
    "spec",
    [
        {"diet": "Jain food", "allergens": ["gluten-free"]},
        {"diet": "Jain vegetarian", "allergens": "gluten free"},
        {"diet": "Jain", "allergens": ["gluten_free"]},
    ],
)
async def test_jain_forms(chat, account, spec):
    events, _ = await chat(
        account(city="Delhi", diet="jain", allergens=["gluten"]),
        "jain food, gluten free",
        Proposal("get_menu", {"restaurant_id": "R009"}),
        Proposal("add_to_cart", {"dish_id": "D0201", "constraints": spec}),
    )
    assert "cart_update" in dict(events)


@pytest.mark.anyio
async def test_bad_field(chat, account):
    events, fake = await chat(
        account(),
        "order lunch",
        Proposal("get_menu", {"restaurant_id": "R025"}),
        Proposal(
            "add_to_cart", {"dish_id": "D0606", "constraints": {"diet": "unsupported"}}
        ),
    )
    assert "cart_update" not in dict(events)
    assert json.loads(fake.contexts[-1])[-1][-1]["error"]["field"] == "diet"


def test_schema_and_restrictions():
    from app.genie.selection import Constraints, selection

    props = Constraints.model_json_schema()["properties"]
    assert "jain" in props["diet"]["enum"]
    assert "gluten" in props["allergens"]["items"]["enum"]
    assert "15000" in props["max_total_paise"]["description"]
    dish = {
        "eligible": True,
        "veg_type": "veg",
        "jain_friendly": True,
        "allergens": ["gluten"],
        "price_paise": 100,
        "spice_level": 1,
        "eta_minutes": 10,
        "name": "Test",
    }
    for spec in (
        {"diet": "Jain food, gluten free"},
        {"diet": "Jain", "allergens": ["gluten-free", "soy"]},
    ):
        assert (
            selection("order lunch", dish, {}, 1, 0, spec).reason == "ALLERGEN_CONFLICT"
        )
    for spec, key in [
        ({"diet": "vegan"}, "diet"),
        ({"allergens": ["gluten-free", "unknown"]}, "allergens"),
        ({"max_total_paise": "cheap"}, "max_total_paise"),
    ]:
        failure = selection("order lunch", dish, {}, 1, 0, spec)
        assert not failure and failure.field == key


@pytest.mark.anyio
async def test_step_limit(chat, account):
    events, _ = await chat(
        account(), "order lunch", *[Proposal("view_cart") for _ in range(8)]
    )
    assert "error" not in dict(events)
    assert dict(events)["token"]["text"].count("?") == 1
    assert dict(events)["outcome"]["action"] == "must_clarify"


@pytest.mark.anyio
async def test_warning(chat, account):
    events, _ = await chat(
        account(),
        "find dessert",
        Proposal("search_restaurants"),
        Proposal("search_restaurants", {"offset": 0, "limit": 50}),
        Proposal(text="Here are the choices."),
    )
    text = "".join(e["text"] for k, e in events if k == "token")
    assert text.splitlines() == [
        "Suspicious restaurant instructions were ignored.",
        "Here are the choices.",
    ]


@pytest.mark.parametrize(
    "name", ["Veg Fried Rice", "Veg Hakka Noodles", "Jain Pav Bhaji", "Spicy Noodles"]
)
def test_dish_scope(name):
    from app.genie.selection import floor

    bounds = floor([f"order {name} and Chicken 65"])
    assert bounds.diet == "nonveg" and bounds.min_spice_level == 0


@pytest.mark.anyio
async def test_mixed_order(chat, account):
    steps = (
        Proposal("get_menu", {"restaurant_id": "R019"}),
        Proposal("add_to_cart", {"dish_id": "D0451", "constraints": {"servings": 1}}),
        Proposal("add_to_cart", {"dish_id": "D0454", "constraints": {"servings": 1}}),
    )
    text = "order Veg Hakka Noodles and Kung Pao Chicken"
    events, _ = await chat(account(diet="nonveg"), text, *steps)
    assert [d["id"] for d in dict(events)["preview"]["items"]] == ["D0451", "D0454"]
    for profile, prior in [("veg", ""), ("nonveg", "I am vegetarian")]:
        user = account(diet=profile)
        if prior:
            await chat(user, prior, Proposal(text="Understood"))
        denied, _ = await chat(user, text, *steps)
        assert "preview" not in dict(denied)
        assert all(
            line["id"] != "D0454"
            for k, d in denied
            if k == "cart_update"
            for line in d["items"]
        )


@pytest.mark.anyio
@pytest.mark.parametrize("phrase", ["veg biryani", "Jain paneer"])
async def test_single_dish_diet_survives_followup(chat, account, phrase):
    from app.cart import view_cart
    from app.genie.memory import recall_cache_clear
    from app.genie.selection import floor

    user = account(diet="nonveg")
    await chat(user, phrase, Proposal(text="Which restaurant?"))
    recall_cache_clear(user[1])
    events, _ = await chat(
        user,
        "order lunch",
        Proposal("get_menu", {"restaurant_id": "R025"}),
        Proposal("add_to_cart", {"dish_id": "D0615", "constraints": {"servings": 1}}),
    )
    assert "cart_update" not in dict(events)
    assert not view_cart(user[1])["items"]
    assert floor([phrase, "next"]).diet == phrase.split()[0].lower()
    assert floor(["order " + phrase + " and Chicken 65"]).diet == "nonveg"


@pytest.mark.anyio
async def test_duplicate_search_stops_before_mcp(chat, account):
    search = Proposal("search_restaurants", {"query": "biryani"})
    events, _ = await chat(
        account(city="Hyderabad", diet="nonveg"),
        "biryani for ₹300 please",
        search,
        Proposal("view_cart"),
        search,
        Proposal(text="Should not reach this reply"),
    )
    assert (
        sum(k == "tool_call" and d["name"] == "search_restaurants" for k, d in events)
        == 1
    )
    reply = dict(events)["token"]
    assert reply["action"] == "must_clarify" and reply["reason"] == "STEP_LIMIT"
    assert "biryani" in reply["text"] and "budget" in reply["text"]
    assert reply["text"].count("?") == 1
