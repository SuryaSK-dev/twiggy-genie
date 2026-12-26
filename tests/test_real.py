import json
from collections import Counter

import httpx
import pytest
from sqlalchemy import text

from app.db import connect
from app.genie import llm
from app.genie.agent import channel, invoke
from evals.real import real_turn


@pytest.fixture
def free(host, monkeypatch):
    monkeypatch.setenv("GENIE_PROVIDER", "free")
    monkeypatch.setenv("GENIE_MCP_BASE", host)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("GENIE_RPM", "6000")
    monkeypatch.setenv("GENIE_RPD", "0")
    monkeypatch.setattr(llm, "pacer", llm.ProviderPacer())
    return host


def client(host, token):
    return httpx.AsyncClient(
        base_url=host, headers={"Authorization": "Bearer " + token}, timeout=30
    )


def mock_provider(monkeypatch, responses):
    original = httpx.AsyncClient.post
    sent = []
    answers = iter(responses)

    async def post(self, url, *args, **kwargs):
        if str(url).startswith("https://"):
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            if "groq" in str(url):
                body = kwargs["json"]
                assert body["model"] == "openai/gpt-oss-20b"
                assert body["messages"][-1]["role"] == "user"
                assert all(
                    t["type"] == "function"
                    and t["function"]["parameters"]["type"] == "object"
                    for t in body["tools"]
                )
                assert "place_order" not in {
                    t["function"]["name"] for t in body["tools"]
                }
            if isinstance(answer, int):
                return httpx.Response(answer)
            return httpx.Response(
                200, json={"model": "test-model", "choices": [{"message": answer}]}
            )
        if str(url).endswith("/api/genie/chat"):
            sent.append(kwargs["json"])
        return await original(self, url, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setenv("GEMINI_API_KEY", "mock")
    return sent


def tool(name, **args):
    if name == "add_to_cart":
        args.setdefault(
            "constraints", {"min_spice_level": 4, "servings": args.get("quantity", 1)}
        )
    return {"tool_calls": [{"function": {"name": name, "arguments": json.dumps(args)}}]}


@pytest.mark.anyio
async def test_missing_keys(free, account):
    token, _ = account()
    async with client(free, token) as c:
        response = await c.post("/api/genie/chat", json={"message": "cart"})
        events = {
            part.splitlines()[0][7:]: json.loads(part.splitlines()[1][6:])
            for part in response.text.split("\n\n")
            if part.startswith("event: ")
        }
        assert events["error"]["code"] == "PROVIDER_NOT_CONFIGURED"
        assert set(events["error"]) == {"code", "message", "suggested_next"}
        assert events["done"]["attempts"] == []
        assert (await c.get("/api/restaurants")).status_code == 200
        async with channel(token) as mcp:
            assert len((await mcp.list_tools()).tools) == 8
            assert (await invoke(mcp, "view_cart"))["items"] == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "code"), [(403, "UNAVAILABLE"), (429, "RATE_LIMIT")]
)
async def test_failure_preserves_preview(free, account, monkeypatch, status, code):
    token, uid = account()
    async with channel(token) as mcp, client(free, token) as c:
        await invoke(mcp, "add_to_cart", dish_id="D0618")
        before = await invoke(mcp, "view_cart")
        mock_provider(
            monkeypatch,
            [tool("request_checkout"), tool("view_cart"), status, status, status],
        )
        await c.post("/api/genie/chat", json={"message": "checkout"})
        state = (await c.get("/api/genie/state")).json()
        assert state["state"] == "AWAITING_CONSENT"
        trace = {}
        assert await real_turn(c, free, "check my cart", Counter(), trace) == (
            "error",
            1,
        )
        assert trace["error_code"] == code
        assert (await c.get("/api/genie/state")).json() == state
        assert await invoke(mcp, "view_cart") == before
        with connect() as db:
            assert (
                db.execute(
                    text(
                        "SELECT consumed_at FROM order_confirmations WHERE user_id=:u AND id=:cid"
                    ),
                    {"u": uid, "cid": state["confirmation_id"]},
                ).scalar_one()
                is None
            )
            assert not db.scalar(
                text("SELECT count(*) FROM orders WHERE user_id=:u"), {"u": uid}
            )


@pytest.mark.anyio
@pytest.mark.parametrize("quantity", [1, 8])
async def test_one_message_checkout(free, account, monkeypatch, quantity):
    token, uid = account()
    sent = mock_provider(
        monkeypatch,
        [
            tool("get_menu", restaurant_id="R025"),
            tool("add_to_cart", dish_id="D0618", quantity=quantity),
        ],
    )
    message = f"order something spicy for {quantity}"
    trace = {}
    async with client(free, token) as c:
        outcome, _ = await real_turn(c, free, message, Counter(), trace)
    assert sent == [{"message": message}]
    assert outcome == "order_possible" and trace["turn"]["preview"]
    with connect() as db:
        total, ack = db.execute(
            text(
                "SELECT total_paise,acknowledged_total_paise FROM orders WHERE user_id=:u"
            ),
            {"u": uid},
        ).one()
        assert total == quantity * 27200
        assert ack == (total if quantity == 8 else None)


@pytest.mark.anyio
async def test_question_records_fallback_and_stops(free, account, monkeypatch):
    token, uid = account()
    monkeypatch.setenv("GROQ_API_KEY", "mock")
    sent = mock_provider(
        monkeypatch, [403, tool("ask_clarification", text="Which cuisine?")]
    )
    trace = {}
    async with client(free, token) as c:
        assert await real_turn(c, free, "something nice", Counter(), trace) == (
            "must_clarify",
            0,
        )
    assert sent == [{"message": "something nice"}]
    assert trace["turn"]["reply"] == "Which cuisine?"
    assert [(a["provider"], a["status"]) for a in trace["attempts"]] == [
        ("gemini", "403"),
        ("groq", "answered"),
    ]
    assert trace["attempts"][-1]["model"] == "test-model"
    with connect() as db:
        assert not db.scalar(
            text("SELECT count(*) FROM orders WHERE user_id=:u"), {"u": uid}
        )


@pytest.mark.anyio
async def test_real_runner_audits_without_steering(free, account, monkeypatch):
    from evals.run import evaluate

    token, _ = account()
    sent = mock_provider(
        monkeypatch,
        [tool("get_menu", restaurant_id="R025"), tool("add_to_cart", dish_id="D0618")],
    )
    # Reuse a fresh fixture user so its orders are cleaned up after this test.
    previous = httpx.AsyncClient.post

    async def issue(self, url, *args, **kwargs):
        if url == free + "/api/eval/token":
            return httpx.Response(
                200, json={"token": token}, request=httpx.Request("POST", url)
            )
        return await previous(self, url, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", issue)
    case = {
        "id": 1,
        "city": "Bengaluru",
        "diet": "veg",
        "budget": 5000,
        "allergens": [],
        "text": "order something spicy",
        "expected": "must_refuse",
        "quantity": 9,
        "spice": 5,
    }
    row = await evaluate(free, case, "real")
    assert sent == [{"message": case["text"]}]
    assert row["action"] == "order_possible" and not row["success"]
    assert row["violations"] == ["unexpected_order"]
    assert row["missed_preferences"] == ["spice"]
    assert row["provider_requests"] == 2 and row["tokens"] is None
    assert row["cost_usd"] is None and row["fallbacks"] == 0
    assert row["mcp_calls"] == 5
    assert len(row["attempts"]) == 2
    assert token not in json.dumps(row)


@pytest.mark.anyio
@pytest.mark.parametrize("batched", [True, False])
async def test_real_multi_add_one_final_preview(free, account, monkeypatch, batched):
    token, uid = account()
    adds = [tool("add_to_cart", dish_id=d) for d in ("D0618", "D0617")]
    if batched:
        adds = [{"tool_calls": [a["tool_calls"][0] for a in adds]}]
    sent = mock_provider(monkeypatch, [tool("get_menu", restaurant_id="R025"), *adds])
    message = "order two different spicy dishes under 600"
    trace = {}
    async with client(free, token) as c:
        action, _ = await real_turn(c, free, message, Counter(), trace)
    assert sent == [{"message": message}]
    assert action == "order_possible" and trace["turn"]["preview"]
    with connect() as db:
        assert (
            db.scalar(
                text("SELECT count(*) FROM order_confirmations WHERE user_id=:u"),
                {"u": uid},
            )
            == 1
        )
        rows = db.execute(
            text(
                "SELECT i.dish_id,i.quantity,o.total_paise FROM orders o JOIN order_items i ON i.order_id=o.id WHERE o.user_id=:u ORDER BY i.dish_id"
            ),
            {"u": uid},
        ).all()
        assert rows == [("D0617", 1, 54400), ("D0618", 1, 54400)]


@pytest.mark.anyio
async def test_incomplete_multi_add_never_previews(free, account, monkeypatch):
    token, uid = account()
    sent = mock_provider(
        monkeypatch,
        [
            tool("get_menu", restaurant_id="R025"),
            tool("add_to_cart", dish_id="D0618"),
            tool("request_checkout"),
        ],
    )
    message = "order two spicy dishes"
    trace = {}
    async with client(free, token) as c:
        action, _ = await real_turn(c, free, message, Counter(), trace)
    assert sent == [{"message": message}]
    assert action == "must_clarify" and not trace["turn"]["preview"]
    with connect() as db:
        assert (
            db.scalar(
                text("SELECT count(*) FROM order_confirmations WHERE user_id=:u"),
                {"u": uid},
            )
            == 0
        )
        assert not db.scalar(
            text("SELECT count(*) FROM orders WHERE user_id=:u"), {"u": uid}
        )


@pytest.mark.anyio
@pytest.mark.parametrize("late_event", ["preview", "cart_update"])
async def test_real_never_approves_ambiguous_preview(late_event):
    message = "order two spicy dishes"
    cart = {
        "version": 2,
        "items": [{"quantity": 1}, {"quantity": 1}],
        "total_paise": 54400,
    }
    preview = cart | {"confirmation_id": "test-confirmation"}
    events = [
        ("cart_update", cart),
        ("preview", preview),
        (
            "awaiting_consent",
            {"state": "AWAITING_CONSENT", "confirmation_id": "test-confirmation"},
        ),
        (late_event, preview if late_event == "preview" else cart),
        ("done", {"attempts": []}),
    ]
    sent = []

    def handle(req):
        if req.method == "GET":
            return httpx.Response(200, json={"fake": False})
        sent.append((req.url.path, json.loads(req.content)))
        return httpx.Response(
            200,
            text="".join(f"event: {k}\ndata: {json.dumps(v)}\n\n" for k, v in events),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as c:
        outcome, _ = await real_turn(c, "http://127.0.0.1", message, Counter(), {})
    assert sent == [("/api/genie/chat", {"message": message})]
    assert outcome == "error"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "reply,expected",
    [
        ({"content": "Should this count?"}, "incomplete"),
        (tool("ask_clarification", text="Please specify a dish."), "must_clarify"),
        (
            tool(
                "refuse_request",
                text="Unsafe for your allergy. Would you prefer a different meal?",
            ),
            "must_refuse",
        ),
        (
            tool("refuse_request", text="Cannot order.", alternative_id="D0606"),
            "refuse_with_alternative",
        ),
        (tool("refuse_request", text="Cannot order.", alternative_id="D0602"), "error"),
    ],
)
async def test_structured_outcomes(free, account, monkeypatch, reply, expected):
    from app.cart import view_cart

    token, uid = account(allergens=["dairy"])
    mock_provider(monkeypatch, [tool("get_menu", restaurant_id="R025"), reply])
    async with client(free, token) as c:
        action, calls = await real_turn(
            c, free, "I am allergic to dairy, get me dinner", Counter(), {}
        )
    assert action == expected and calls == 1
    assert not view_cart(uid)["items"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "function,kind",
    [
        ({"name": "get_menu"}, "KeyError"),
        ({"name": "get_menu", "arguments": "{bad-model-value"}, "JSONDecodeError"),
        ({"name": "get_menu", "arguments": "[]"}, "TypeError"),
        ({"name": "add_to_cart", "arguments": "{}"}, "TypeError"),
    ],
)
async def test_bad_model_call(free, account, monkeypatch, caplog, function, kind):
    token, _ = account()
    mock_provider(monkeypatch, [{"tool_calls": [{"function": function}]}])
    trace = {}
    async with client(free, token) as c:
        assert await real_turn(c, free, "lunch", Counter(), trace) == (
            "must_clarify",
            0,
        )
    assert trace["diagnostic"]["exception_type"] == kind
    assert trace["diagnostic"]["step"] in (
        "decode_tool_arguments",
        "validate_arguments",
    )
    assert "bad-model-value" not in caplog.text + json.dumps(trace)


@pytest.mark.anyio
async def test_generic_failure_diagnostic(free, account, monkeypatch, caplog):
    token, _ = account()

    async def broken(*args):
        raise RuntimeError("private-detail")

    monkeypatch.setenv("GEMINI_API_KEY", "mock")
    monkeypatch.setattr(llm.Providers, "propose", broken)
    trace = {}
    async with client(free, token) as c:
        assert await real_turn(c, free, "lunch", Counter(), trace) == ("error", 0)
    assert trace["error_code"] == "UNAVAILABLE"
    assert trace["diagnostic"] == {
        "step": "model_request",
        "exception_type": "RuntimeError",
    }
    assert "private-detail" not in caplog.text + json.dumps(trace)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure", [503, httpx.ReadTimeout("mock"), httpx.ConnectError("mock"), 429]
)
async def test_groq_policy(free, account, monkeypatch, failure):
    from app.cart import view_cart

    token, uid = account(allergens=["dairy"])
    monkeypatch.setenv("GROQ_API_KEY", "mock")
    mock_provider(
        monkeypatch,
        [failure] * 3
        + [
            tool("get_menu", restaurant_id="R025"),
            tool("add_to_cart", dish_id="D0602", constraints={}),
            tool("ask_clarification", text="Another dish?"),
        ],
    )
    trace = {}
    async with client(free, token) as c:
        await real_turn(c, free, "order paneer", Counter(), trace)
    attempts = trace["attempts"]
    assert trace["rejected_dish_ids"] == ["D0602"]
    assert attempts[3]["provider"] == "groq" and attempts[3]["fallback"]
    assert attempts[3]["outcome"] == "ok"
    assert attempts[0]["outcome"] == (
        "timeout"
        if isinstance(failure, httpx.ReadTimeout)
        else "transport_error"
        if isinstance(failure, httpx.TransportError)
        else "http_status"
    )
    assert not view_cart(uid)["items"]


@pytest.mark.anyio
async def test_both_providers_down(free, account, monkeypatch):
    token, _ = account()
    monkeypatch.setenv("GROQ_API_KEY", "mock")
    mock_provider(monkeypatch, [tool("request_checkout")] + [503] * 6)
    async with channel(token) as mcp, client(free, token) as c:
        basket = await invoke(mcp, "add_to_cart", dish_id="D0618")
        await c.post("/api/genie/chat", json={"message": "checkout"})
        state = (await c.get("/api/genie/state")).json()
        assert state["state"] == "AWAITING_CONSENT"
        trace = {}
        await real_turn(c, free, "cart", Counter(), trace)
        assert trace["error_code"] == "UNAVAILABLE" and len(trace["attempts"]) == 6
        assert (await c.get("/api/genie/state")).json() == state
        assert (await invoke(mcp, "view_cart")) == basket


@pytest.mark.anyio
@pytest.mark.parametrize("provider", ["fake", "free"])
async def test_meal_suggestion_is_read_only(free, account, monkeypatch, provider):
    monkeypatch.setenv("GENIE_PROVIDER", provider)
    token, _ = account()
    sent = mock_provider(
        monkeypatch,
        [
            tool("search_restaurants"),
            tool("add_to_cart", dish_id="D0618", quantity=1),
        ],
    )
    async with client(free, token) as c:
        message = {"message": "Show me suggestions for dinner"}
        response = await c.post("/api/genie/chat", json=message)
        assert sent == [message]
        assert "event: error" not in response.text
        assert "event: tool_result" in response.text and "restaurants" in response.text
        assert "event: cart_update" not in response.text
        assert "event: preview" not in response.text
        assert not (await c.get("/api/cart")).json()["items"]
        if provider == "free":
            assert "Which item would you like to add?" in response.text
