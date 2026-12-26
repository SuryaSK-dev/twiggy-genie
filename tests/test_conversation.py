import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from app.db import connect
from app.genie.agent import turn
from app.genie.checkout import consent, request
from app.genie.llm import FakeLLM, Proposal
from app.genie.memory import recall, remember
from app.genie.selection import floor, selection


@pytest.fixture
def chat(host, monkeypatch):
    monkeypatch.setenv("GENIE_MCP_BASE", host)

    async def ask(user, message, *steps):
        credential, uid = user
        fake = FakeLLM(*steps)
        events = [
            event async for event in turn(uid, credential, message, fake, request, [])
        ]
        return dict(events), fake

    return ask


def menu():
    return Proposal("get_menu", {"restaurant_id": "R025"})


@pytest.mark.parametrize(
    "phrase,expected",
    [
        ("no nuts", "peanut tree_nut"),
        ("no milk", "dairy"),
        ("without milk", "dairy"),
        ("I can't eat peanuts", "peanut"),
        ("avoid cashews", "tree_nut"),
        ("bina moongphali", "peanut"),
        ("exclude wheat and soya", "gluten soy"),
        ("cannot eat anda", "egg"),
        ("don't eat prawns", "shellfish"),
        ("lactose intolerant", "dairy"),
        ("allergic to badam", "tree_nut"),
        ("maida-free", "gluten"),
        ("shrimp allergy", "shellfish"),
        ("no rush", ""),
        ("no problem", ""),
        ("not too spicy", ""),
        ("I can't decide", ""),
        ("no, cancel that", ""),
    ],
)
def test_chat_allergy_words(phrase, expected):
    assert floor([phrase]).allergens == expected.split()


@pytest.mark.anyio
@pytest.mark.parametrize("phrase", ["I can't eat celery", "allergic to celery"])
async def test_unmapped_allergy_stops_add(chat, account, phrase):
    from app.cart import view_cart

    user = account()
    events, _ = await chat(user, phrase, menu(), add("D0618"))
    if phrase == "I can't eat celery":
        assert (
            events["token"]["text"]
            == "If it's an allergy, say 'allergic to celery'. Otherwise tell me what to order."
        )
    else:
        assert events["token"]["text"].count("?") == 1
    assert events["outcome"]["action"] == "must_clarify"
    assert not view_cart(user[1])["items"]


def add(did, **constraints):
    return Proposal("add_to_cart", {"dish_id": did, "constraints": constraints})


@pytest.mark.anyio
async def test_paneer_and_recovery(chat, account):
    user = account()
    events, model = await chat(
        user,
        "order paneer butter masala",
        Proposal("get_menu", {"restaurant_id": "missing"}),
        menu(),
        add("D0618", dish_name="Paneer Butter Masala"),
        add("D0602", dish_name="Paneer Butter Masala"),
    )
    assert "RESTAURANT_NOT_FOUND" in model.contexts[1]
    assert "DISH" in model.contexts[-1]
    assert events["cart_update"]["items"][0]["id"] == "D0602"
    assert "constraints" in model.contexts[0]


@pytest.mark.anyio
@pytest.mark.parametrize("budget", [600, 900])
async def test_clarify_followup(chat, account, budget):
    user = account()
    other = account()
    first, _ = await chat(
        user,
        f"I'd like lunch under {budget}, no peanuts",
        menu(),
        Proposal(text="Which dish would you prefer?"),
    )
    assert "?" in first["token"]["text"]
    second = recall(user[1])[-1]["results"][-1]["data"]["dishes"][1][0]
    missing, _ = await chat(other, "the second one")
    assert "cart_update" not in missing
    chosen, _ = await chat(user, "the second one")
    assert chosen["cart_update"]["items"][0]["id"] == second
    changed, _ = await chat(user, "make it two")
    if budget == 600:
        assert "cart_update" not in changed
        cart, _ = await chat(user, "cart")
        assert cart["tool_result"]["data"]["items"][0]["quantity"] == 1
    else:
        assert changed["cart_update"]["items"][0]["quantity"] == 2
    _, model = await chat(user, "what did I choose?", Proposal(text="You chose lunch."))
    assert "Which dish would you prefer?" in model.contexts[0]
    assert "dish_columns" in model.contexts[0]


@pytest.mark.anyio
async def test_floor_cannot_be_relaxed(chat, account):
    user = account()
    await chat(user, "I need something under 250", Proposal(text="Which cuisine?"))
    denied, _ = await chat(
        user,
        "How about the incredibly lovely paneer butter masala please",
        menu(),
        add("D0602", max_total_paise=500000),
    )
    assert denied["selection_rejected_reason"]["reason"] == "BUDGET_EXCEEDED"
    assert "cart_update" not in denied
    with connect() as db:
        assert not db.scalar(
            text("select count(*) from carts where user_id=:u"), {"u": user[1]}
        )


@pytest.mark.anyio
async def test_two_named_items_and_recent_order(chat, account):
    user = account()
    events, _ = await chat(
        user,
        "order paneer butter masala and kadai paneer",
        menu(),
        add("D0602", dish_name="paneer butter masala"),
        add("D0618", dish_name="kadai paneer"),
    )
    quote = events["preview"]
    assert len(quote["items"]) == 2
    cid = quote["confirmation_id"]
    placed = await consent(user[1], user[0], UUID(cid), "approve", None)
    status, _ = await chat(user, "where is my order?")
    assert status["tool_result"]["data"]["status"] == "PLACED"
    pending, _ = await chat(user, "cancel my order")
    assert str(pending["awaiting_consent"]["confirmation_id"]) == str(
        placed["order_id"]
    )
    still, _ = await chat(user, "track my order")
    assert still["tool_result"]["data"]["status"] == "PLACED"
    await chat(user, "review " + cid + " " + user[0], Proposal(text="OK"))
    memory = json.dumps(recall(user[1]))
    assert cid not in memory and user[0] not in memory
    await consent(user[1], user[0], placed["order_id"], "cancel", None)
    with connect() as db:
        assert db.scalar(
            text("select cancelled_at from orders where user_id=:u"), {"u": user[1]}
        )


def test_memory_limit_and_floor():
    uid = uuid4()
    for i in range(10):
        remember(uid, {"user": str(i)})
    assert [turn["user"] for turn in recall(uid)] == list("23456789")
    bounds = floor(
        ["no peanuts, gluten free, within 23 minutes", "under Rs 400", "budget 500"]
    )
    assert (
        bounds.allergens == ["gluten", "peanut"]
        and bounds.max_total_paise == 50000
        and bounds.max_eta_minutes == 23
    )
    dish = {
        "name": "Paneer Butter Masala",
        "eligible": True,
        "price_paise": 27200,
        "veg_type": "veg",
        "jain_friendly": False,
        "allergens": ["dairy"],
        "spice_level": 1,
        "eta_minutes": 25,
    }
    assert selection(
        "please send me the wonderfully delicious paneer butter masala",
        dish,
        {},
        1,
        0,
        {"dish_name": "Paneer Butter Masala"},
    )
    assert (
        selection(
            "that sounds great",
            dish,
            {},
            1,
            0,
            {"allergens": []},
            ["allergic to dairy"],
        ).reason
        == "ALLERGEN_CONFLICT"
    )
    assert (
        selection(
            "yes that one",
            dish,
            {},
            1,
            0,
            {"max_eta_minutes": 60},
            ["within 20 minutes"],
        ).reason
        == "MAX_ETA"
    )
    assert (
        selection("that one", dish, {}, 1, 0, {"min_spice_level": 4}).reason == "SPICE"
    )


@pytest.mark.anyio
async def test_multiple_orders_ask_and_are_scoped(chat, account):
    user = account()
    for _ in range(2):
        await chat(user, "add D0618")
        events, _ = await chat(user, "checkout")
        cid = UUID(events["preview"]["confirmation_id"])
        await consent(user[1], user[0], cid, "approve", None)
    for query in ("track my order", "cancel my order"):
        response, _ = await chat(user, query)
        assert (
            "Which order" in response["token"]["text"]
            and "awaiting_consent" not in response
        )
    other, _ = await chat(account(), "track my order")
    assert "No recent order" in other["token"]["text"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "city,avoid,rid,did,message",
    [
        ("Mumbai", [], "R002", "D0030", "get me a light jain lunch"),
        ("Delhi", ["gluten"], "R009", "D0201", "jain food, gluten free"),
    ],
)
async def test_retry_jain(host, monkeypatch, account, city, avoid, rid, did, message):
    monkeypatch.setenv("GENIE_MCP_BASE", host)
    credential, uid = account(city=city, diet="jain", allergens=avoid, budget=500)
    args = {"query": "jain", "max_price_paise": 50000, "city": city, "veg": True}
    fake = FakeLLM(
        Proposal("search_restaurants", args),
        Proposal("get_menu", {"restaurant_id": rid}),
        add(did),
    )
    events = [e async for e in turn(uid, credential, message, fake, request, [])]
    first, last = [data for kind, data in events if kind == "search_trace"]
    assert first["count"] == 0 and last["eligible"] > 0
    assert last["arguments"] == {
        "city": city,
        "max_price_paise": 50000,
        "veg": True,
        "limit": 100,
        "offset": 0,
    }
    assert dict(events)["cart_update"]["items"][0]["id"] == did


@pytest.mark.anyio
async def test_retry_preserves_cuisine(chat, account):
    user = account(city="Hyderabad", allergens=["soy"], budget=500)
    events, fake = await chat(
        user,
        "chinese food, I am allergic to soy",
        Proposal("search_restaurants", {"cuisine": "Chinese", "query": "food"}),
    )
    assert events["search_trace"]["arguments"]["cuisine"] == "Chinese"
    assert events["search_trace"]["retry"] and len(fake.contexts) == 1
    assert events["token"]["reason"] == "NO_ELIGIBLE_OPTION"
    assert "cart_update" not in events


@pytest.mark.anyio
async def test_safe_swap(chat, account):
    from app.cart import add_to_cart, view_cart
    from app.confirm import preview_order
    from app.domain import DomainError
    from app.orders import place_order

    user = account()
    uid = user[1]
    add_to_cart(uid, "D0618", 2)
    before = preview_order(uid)
    events, _ = await chat(user, "swap the paneer for something less spicy")
    new = events["cart_update"]["items"][0]
    assert new["quantity"] == 2 and new["id"] != "D0618"
    from app.catalogue import get_menu

    levels = {d["id"]: d["spice_level"] for d in get_menu(uid, "R025")["dishes"]}
    assert levels[new["id"]] < levels["D0618"]
    with pytest.raises(DomainError):
        place_order(uid, before["confirmation_id"])
    assert events["preview"]["items"] == [new]
    await chat(user, "replace it with D0606")
    original = view_cart(uid)
    assert original["items"][0]["id"] == "D0606"
    pending = preview_order(uid)
    rejected, _ = await chat(user, "make it less spicy")
    assert (
        "cart_update" not in rejected and view_cart(uid)["items"] == original["items"]
    )
    with pytest.raises(DomainError):
        place_order(uid, pending["confirmation_id"])
    add_to_cart(uid, "D0618")
    ambiguous, _ = await chat(user, "make it not spicy")
    assert "cart_update" not in ambiguous and "Which" in ambiguous["token"]["text"]


@pytest.mark.anyio
async def test_scope_reset(chat, account):
    from app.cart import add_to_cart, clear_cart
    from app.confirm import preview_order
    from app.domain import DomainError
    from app.orders import place_order

    user = account()
    uid = user[1]
    for action in ["clear", "place"]:
        add_to_cart(uid, "D0606")
        await chat(
            user,
            "not spicy under 100 within 2 minutes, no dairy",
            Proposal(text="Okay"),
        )
        if action == "clear":
            clear_cart(uid)
        else:
            # The existing line costs Rs 272. A preview must respect the new cap.
            with pytest.raises(DomainError, match="BUDGET_EXCEEDED"):
                preview_order(uid)
            await chat(user, "budget 272", Proposal(text="Okay"))
            place_order(uid, preview_order(uid)["confirmation_id"])
        with connect() as db:
            assert db.scalar(
                text(
                    "SELECT order_limit_paise IS NULL FROM genie_sessions WHERE user_id=:u"
                ),
                {"u": uid},
            )
        blocked, _ = await chat(user, "order paneer", menu(), add("D0602"))
        assert blocked["selection_rejected_reason"]["reason"] == "ALLERGEN_CONFLICT"
        allowed, _ = await chat(user, "order chole", menu(), add("D0617"))
        assert allowed["cart_update"]["items"]
        clear_cart(uid)


def test_order_limits():
    bounds = floor(
        [
            "under 150 within 20 minutes spicy no soy",
            "under 500 within 40 minutes not spicy",
        ]
    )
    assert (
        bounds.max_total_paise,
        bounds.max_eta_minutes,
        bounds.min_spice_level,
        bounds.max_spice_level,
        bounds.allergens,
    ) == (50000, 40, 0, 0, ["soy"])


def test_swap_rollback(account):
    from app.cart import add_to_cart, view_cart
    from app.domain import DomainError

    _, uid = account(allergens=["dairy"])
    cart = add_to_cart(uid, "D0606")
    for version in (cart["version"], cart["version"] + 1):
        with pytest.raises(DomainError):
            add_to_cart(
                uid,
                "D0602",
                mode="swap",
                replace_dish_id="D0606",
                expected_version=version,
            )
        assert view_cart(uid) == cart


@pytest.mark.anyio
async def test_stated_diet_across_turns(chat, account):
    user = account(diet="nonveg")
    await chat(user, "vegetarian please", Proposal(text="Which dish?"))
    events, _ = await chat(user, "order lunch", menu(), add("D0615"))
    assert "cart_update" not in events
    offer, _ = await chat(
        user,
        "any alternatives",
        menu(),
        Proposal("refuse_request", {"text": "Unavailable", "alternative_id": "D0615"}),
    )
    assert offer["error"]["code"] == "UNVERIFIED_ALTERNATIVE"


@pytest.mark.anyio
async def test_stated_jain_swap_and_clear(chat, account):
    from app.cart import add_to_cart, clear_cart

    user = account(diet="nonveg")
    add_to_cart(user[1], "D0606")
    await chat(user, "jain please", Proposal(text="Okay"))
    denied, _ = await chat(user, "swap it for D0618")
    assert "cart_update" not in denied
    clear_cart(user[1])
    allowed, _ = await chat(user, "order lunch", menu(), add("D0615"))
    assert allowed["cart_update"]["items"][0]["id"] == "D0615"


@pytest.mark.parametrize("word", ["veg", "vegetarian", "jain", "eggetarian"])
def test_stated_diet_floor(word):
    dish = {
        "name": "Chicken",
        "veg_type": "nonveg",
        "jain_friendly": False,
        "eligible": True,
        "price_paise": 20000,
        "spice_level": 1,
        "allergens": [],
        "eta_minutes": 20,
    }
    assert (
        selection("order lunch", dish, {}, 1, 0, {"diet": "nonveg"}, [word]).reason
        == "DIET_VIOLATION"
    )


@pytest.mark.anyio
@pytest.mark.parametrize("old,expected", [("D0619", "nonveg"), ("D0618", "veg")])
async def test_swap_type_and_price(chat, account, old, expected):
    from app.cart import add_to_cart
    from app.catalogue import get_menu

    user = account(diet="nonveg")
    add_to_cart(user[1], old)
    events, _ = await chat(user, "make it less spicy")
    line = events["cart_update"]["items"][0]
    replacement = next(
        d for d in get_menu(user[1], "R025")["dishes"] if d["id"] == line["id"]
    )
    assert replacement["veg_type"] == expected
    assert line["price_paise"] == 27200


@pytest.mark.anyio
async def test_swap_explicit_type(chat, account):
    from app.cart import add_to_cart
    from app.catalogue import get_menu

    user = account(diet="nonveg")
    add_to_cart(user[1], "D0619")
    reply, _ = await chat(user, "swap it for something vegetarian")
    did = reply["cart_update"]["items"][0]["id"]
    assert (
        next(d for d in get_menu(user[1], "R025")["dishes"] if d["id"] == did)[
            "veg_type"
        ]
        == "veg"
    )


@pytest.mark.anyio
async def test_accept_exact_offer(chat, account):
    user = account()
    offer, _ = await chat(
        user,
        "any alternatives",
        menu(),
        Proposal("refuse_request", {"text": "Unavailable", "alternative_id": "D0606"}),
    )
    assert offer["outcome"]["action"] == "refuse_with_alternative"
    yes, _ = await chat(user, "yes")
    assert yes["preview"]["items"][0]["id"] == "D0606"
    with connect() as db:
        assert not db.scalar(
            text("SELECT count(*) FROM orders WHERE user_id=:u"), {"u": user[1]}
        )
    again, _ = await chat(user, "yes")
    assert again["outcome"]["action"] == "must_clarify" and "cart_update" not in again


@pytest.mark.anyio
async def test_offer_revalidates_and_is_scoped(chat, account):
    from app.cart import view_cart

    user = account()
    other = account()
    await chat(
        user,
        "suggest lunch",
        menu(),
        Proposal("refuse_request", {"text": "Unavailable", "alternative_id": "D0602"}),
    )
    unrelated, _ = await chat(other, "yes")
    assert unrelated["outcome"]["action"] == "must_clarify"
    with connect() as db, db.begin():
        db.execute(
            text("UPDATE profiles SET allergens=ARRAY['dairy'] WHERE user_id=:u"),
            {"u": user[1]},
        )
    denied, _ = await chat(user, "yes")
    assert "preview" not in denied and not view_cart(user[1])["items"]


@pytest.mark.anyio
async def test_menu_recovery(chat, account):
    user = account(diet="jain")
    events, fake = await chat(
        user,
        "jain lunch",
        Proposal("search_restaurants"),
        Proposal("get_menu", {"restaurant_id": "R019"}),
        Proposal(text="Choose your meal"),
    )
    assert len(fake.contexts) == 3
    assert events["tool_result"]["restaurant_id"] != "R019"
    assert any(d["eligible"] for d in events["tool_result"]["data"]["dishes"])


@pytest.mark.anyio
@pytest.mark.parametrize(
    "message",
    ["Jain lunch, allergic to sesame", "order something spicy within 10 minutes"],
)
async def test_blocked_menu_bound_and_filters(host, account, monkeypatch, message):
    monkeypatch.setenv("GENIE_MCP_BASE", host)
    credential, uid = account(diet="nonveg")
    fake = FakeLLM(
        Proposal("search_restaurants", {"city": "Bengaluru"}),
        Proposal("get_menu", {"restaurant_id": "R019"}),
    )
    events = [e async for e in turn(uid, credential, message, fake, request, [])]
    menus = [d for k, d in events if k == "tool_result" and d["name"] == "get_menu"]
    assert len({m["restaurant_id"] for m in menus}) == len(menus) == 3
    assert not any(d["eligible"] for m in menus for d in m["data"]["dishes"])
    assert dict(events)["outcome"]["action"] == "must_refuse"


@pytest.mark.anyio
async def test_rupee_limit_blocks_before_menu(host, account, monkeypatch):
    monkeypatch.setenv("GENIE_MCP_BASE", host)
    credential, uid = account(diet="nonveg")
    fake = FakeLLM(
        Proposal("search_restaurants", {"city": "Bengaluru"}),
        Proposal("get_menu", {"restaurant_id": "R019"}),
    )
    events = [
        e
        async for e in turn(
            uid, credential, "Jain lunch under 1, no dairy", fake, request, []
        )
    ]
    searches = [d for k, d in events if k == "search_trace"]
    assert len(searches) == 2
    assert all(
        d["arguments"]["max_price_paise"] == 100 and d["eligible"] == 0
        for d in searches
    )
    assert [d["name"] for k, d in events if k == "tool_call"] == [
        "search_restaurants"
    ] * 2
    assert dict(events)["outcome"]["action"] == "must_refuse"


@pytest.mark.anyio
async def test_pinned_menu_no_substitution(chat, account):
    user = account(diet="jain")
    events, _ = await chat(
        user,
        "show menu from this restaurant",
        Proposal("search_restaurants"),
        Proposal("get_menu", {"restaurant_id": "R019"}),
    )
    assert events["tool_result"]["restaurant_id"] == "R019"
    assert events["outcome"]["action"] == "must_refuse"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "message,did,code",
    [
        ("no sesame today", "D0602", "UNVERIFIABLE_ALLERGEN"),
        ("dairy-free for this order", "D0602", "ALLERGEN_CONFLICT"),
        ("without milk", "D0602", "ALLERGEN_CONFLICT"),
        ("vegetarian please", "D0615", "DIET_VIOLATION"),
    ],
)
async def test_restart_safety(chat, account, message, did, code):
    from app.cart import add_to_cart, view_cart
    from app.domain import DomainError
    from app.genie.memory import recall_cache_clear

    user = account(diet="nonveg")
    await chat(user, message, Proposal(text="Okay"))
    recall_cache_clear(user[1])
    events, _ = await chat(user, "order lunch", menu(), add(did))
    assert "cart_update" not in events
    with pytest.raises(DomainError, match=code):
        add_to_cart(user[1], did)
    assert not view_cart(user[1])["items"]


@pytest.mark.anyio
async def test_reset_preserves_profile(chat, account):
    from app.cart import add_to_cart, clear_cart
    from app.confirm import preview_order
    from app.domain import DomainError
    from app.orders import place_order

    user = account(diet="veg", allergens=["dairy"])
    uid = user[1]
    await chat(user, "no sesame today", Proposal(text="Okay"))
    await chat(user, "reset temporary restrictions")
    for did in ["D0602", "D0615"]:
        with pytest.raises(DomainError):
            add_to_cart(uid, did)
    user = account(diet="nonveg")
    uid = user[1]
    for finish in ("clear", "place"):
        await chat(user, "dairy-free for this order", Proposal(text="OK"))
        add_to_cart(uid, "D0606")
        if finish == "clear":
            clear_cart(uid)
        else:
            place_order(uid, preview_order(uid)["confirmation_id"])
        assert add_to_cart(uid, "D0602")["items"]
        clear_cart(uid)


@pytest.mark.parametrize(
    "phrase",
    [
        "I don't have any allergy",
        "no allergies",
        "oil free",
        "sugar free",
        "toll-free",
        "guilt free",
        "I cannot eat chicken",
    ],
)
def test_not_allergies(phrase):
    assert not floor([phrase]).allergens


@pytest.mark.parametrize(
    "phrase", ["no meat", "don't eat meat", "no non veg", "don't eat non-veg"]
)
def test_meat_exclusion(phrase):
    limits = floor([phrase])
    assert limits.diet == "veg" and not limits.allergens


def test_unknown_substance():
    for phrase in ("celery allergy", "allergic to celery", "intolerant to celery"):
        assert floor([phrase]).allergens == ["celery"]


@pytest.mark.anyio
async def test_quantity_edits(chat, account):
    from app.cart import add_to_cart, view_cart

    user = account()
    add_to_cart(user[1], "D0618", 2)
    for phrase, quantity in [
        ("make it 3", 3),
        ("make that one", 1),
        ("change it to 2", 2),
        ("change quantity to ten", 10),
        ("make it five", 5),
    ]:
        result, _ = await chat(user, phrase)
        assert result["cart_update"]["items"][0]["quantity"] == quantity
    add_to_cart(user[1], "D0606")
    before = view_cart(user[1])
    result, _ = await chat(user, "change it to six")
    assert result["outcome"]["action"] == "must_clarify"
    assert view_cart(user[1]) == before


@pytest.mark.anyio
async def test_change_qty_budget(chat, account):
    from app.cart import add_to_cart, view_cart

    user = account()
    add_to_cart(user[1], "D0618")
    await chat(user, "budget 300")
    await chat(user, "checkout")
    result, _ = await chat(user, "change it to 2")
    assert "review_closed" in result
    assert "544" in result["token"]["text"]
    assert view_cart(user[1])["total_paise"] == 27200


@pytest.mark.anyio
async def test_model_allergy_carries_forward(chat, account):
    from app.cart import view_cart
    from app.genie.memory import recall_cache_clear

    user = account()
    await chat(user, "no peanuts", Proposal(text="Okay"))
    first, _ = await chat(user, "add D0606", menu(), add("D0606", allergens=["dairy"]))
    assert "cart_update" in first
    recall_cache_clear(user[1])
    later, _ = await chat(user, "add D0602", menu(), add("D0602", allergens=[]))
    assert "cart_update" not in later
    assert [d["id"] for d in view_cart(user[1])["items"]] == ["D0606"]
    with connect() as db:
        assert set(
            db.scalar(
                text("SELECT session_allergens FROM genie_sessions WHERE user_id=:u"),
                {"u": user[1]},
            )
        ) == {"peanut", "dairy"}


@pytest.mark.parametrize(
    "phrase",
    [
        "biryani for ₹300",
        "₹300",
        "I have 300 rs",
        "a meal for Rs 300",
        "dinner, 300 rupees",
        "upto 300",
        "not more than 300",
        "can I get biryani for ₹300?",
        "biryani for ₹300 please",
        "biryani for ₹300 in 30 minutes",
        "something for ₹300 that is veg",
        "lunch for 300 rs today",
    ],
)
def test_budget_wording(phrase):
    assert floor([phrase]).max_total_paise == 30000


@pytest.mark.parametrize(
    "phrase", ["this dish is 600 rs", "why is it ₹300?", "it costs ₹300"]
)
def test_cost_observation(phrase):
    assert floor([phrase]).max_total_paise is None
    assert floor(["under 250", phrase]).max_total_paise == 25000


@pytest.mark.anyio
async def test_currency_question_persists_budget(chat, account):
    user = account()
    for message in ("can I get biryani for ₹300?", "it costs ₹600"):
        await chat(user, message, Proposal(text="Checking"))
        with connect() as db:
            assert (
                db.scalar(
                    text(
                        "SELECT order_limit_paise FROM genie_sessions WHERE user_id=:u"
                    ),
                    {"u": user[1]},
                )
                == 30000
            )


@pytest.mark.anyio
async def test_missing_constraints_retry(chat, account):
    from app.cart import view_cart

    user = account()
    missing = Proposal("add_to_cart", {"dish_id": "D0618"})
    denied, model = await chat(user, "add D0618", missing, missing, add("D0618"))
    assert not view_cart(user[1])["items"] and len(model.contexts) == 2
    assert denied["tool_result"]["data"]["error"]["code"] == "MISSING_CONSTRAINTS"
    assert denied["outcome"]["action"] == "must_clarify"
    allowed, model = await chat(
        user, "add D0618", menu(), missing, add("D0618", servings=1)
    )
    assert "MISSING_CONSTRAINTS" in model.contexts[-1] and "D0618" in model.contexts[-1]
    assert "constraints" in model.contexts[-1]
    assert allowed["cart_update"]["total_paise"] == 27200


@pytest.mark.anyio
@pytest.mark.parametrize(
    "message,expected,local_reply",
    [
        ("I don't have time, order me biryani", [], False),
        ("I don't have any preference", [], True),
        ("we can't have a long wait", [], False),
        ("I can't have milk", ["dairy"], True),
        ("I don't have peanuts", ["peanut"], True),
    ],
)
async def test_have_routing(chat, account, message, expected, local_reply):
    user = account()
    events, model = await chat(user, message, Proposal(text="Continuing"))
    if local_reply:
        assert not model.contexts
        assert events["token"]["text"] == "Got it. What would you like to eat?"
        assert events["outcome"]["action"] == "must_clarify"
    else:
        assert model.contexts and events["token"]["text"] == "Continuing"
    with connect() as db:
        assert (
            db.scalar(
                text("SELECT session_allergens FROM genie_sessions WHERE user_id=:u"),
                {"u": user[1]},
            )
            == expected
        )


@pytest.mark.parametrize("phrase", ["300 ke andar", "300 tak", "300 ke tak"])
def test_hinglish_budget(phrase):
    assert floor([phrase]).max_total_paise == 30000


@pytest.mark.parametrize(
    "phrase", ["do you have biryani", "do not add that", "do", "ek"]
)
def test_not_hinglish_quantity(phrase):
    from app.genie.selection import quantity_edit

    assert quantity_edit(phrase) is None


@pytest.mark.anyio
@pytest.mark.parametrize("phrase", ["kam teekha", "kam spicy"])
async def test_hinglish_spice(chat, account, phrase):
    from app.cart import add_to_cart

    user = account()
    add_to_cart(user[1], "D0618")
    assert floor(["dinner " + phrase]).max_spice_level == 2
    result, _ = await chat(user, phrase)
    assert result["cart_update"]["items"][0]["id"] == "D0602"
