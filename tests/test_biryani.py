import pytest

from app.catalogue import search_restaurants
from app.genie.agent import turn
from app.genie.checkout import request
from app.genie.llm import FakeLLM, Proposal


@pytest.mark.anyio
@pytest.mark.parametrize("city", ["Hyderabad", "Mumbai", "Chennai"])
async def test_from_search(host, monkeypatch, account, city):
    monkeypatch.setenv("GENIE_MCP_BASE", host)
    credential, uid = account(city=city, budget=500, diet="nonveg")
    filters = {"query": "chicken biryani"}
    rows = search_restaurants(uid, **filters)["restaurants"]
    did = next(
        d["id"]
        for r in rows
        for d in r["matching_dishes"]
        if d["eligible"] and d["price_paise"] <= 25000
    )
    model = FakeLLM(
        Proposal("search_restaurants", filters),
        Proposal(
            "add_to_cart",
            {"quantity": 2, "dish_id": did, "constraints": {"servings": 2}},
        ),
    )
    events = [
        e
        async for e in turn(
            uid, credential, "chicken biryani for two", model, request, []
        )
    ]
    calls = [d["name"] for k, d in events if k == "tool_call"]
    assert "get_menu" in calls and calls.index("get_menu") < calls.index("add_to_cart")
    (line,) = dict(events)["cart_update"]["items"]
    assert line["id"] == did and line["quantity"] == 2
