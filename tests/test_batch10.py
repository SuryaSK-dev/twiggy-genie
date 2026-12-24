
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
