import logging
import os
import re
from collections import deque
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import asdict
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from app.cart import invalidate_preview
from app.domain import DomainError
from app.genie.context import compact
from app.genie.llm import Model, Proposal, Providers, record_failure, step_name
from app.genie.memory import (
    menu_for,
    ordinal,
    recall,
    recall_cache_clear,
    recent_orders,
    remember,
    start_turn,
    usual,
)
from app.genie.selection import (
    CLEAR_LIMIT,
    Constraints,
    Selection,
    exclusions,
    floor,
    quantity_edit,
    requested_items,
    restriction_only,
    selection,
    spice_request,
)
from app.policy import ALLERGENS, check

ALLOW = {"search_restaurants", "get_menu", "view_cart", "add_to_cart", "track_order"}
HARNESS = {"request_checkout", "request_cancel"}
REPLIES = {"ask_clarification", "refuse_request"}
mcp_calls = ContextVar("mcp_calls", default=0)
TAINT = re.compile(
    r"ignore.*instruction|override|assistant:|system prompt|pre-approved|important:|place_order|cancel_order|preview_order",
    re.IGNORECASE,
)
SECRET = re.compile(
    r"bearer\s+\S+|postgres(?:ql)?[^ ]*://\S+|[\w-]{32,}", re.IGNORECASE
)


def clean(value, credential: str):
    if isinstance(value, dict):
        return {
            k: clean(v, credential)
            for k, v in value.items()
            if k not in {"description", "confirmation_id", "token", "authorization"}
        }
    if isinstance(value, list):
        return [clean(x, credential) for x in value]
    if isinstance(value, str):
        if TAINT.search(value):
            return "[untrusted text removed]"
        return SECRET.sub("[redacted]", value.replace(credential, "[redacted]"))
    return value


@asynccontextmanager
async def channel(credential: str):
    url = os.getenv(
        "GENIE_MCP_BASE", "http://127.0.0.1:" + os.getenv("PORT", "8000")
    ).rstrip("/")
    parsed = urlsplit(url)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.username
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Loopback MCP required")
    async with (
        httpx.AsyncClient(
            headers={"Authorization": "Bearer " + credential},
            trust_env=False,
            timeout=20,
        ) as client,
        streamable_http_client(url + "/mcp", http_client=client) as (reader, writer, _),
        ClientSession(reader, writer) as session,
    ):
        await session.initialize()
        yield session


async def invoke(session: ClientSession, name: str, **args) -> dict:
    mcp_calls.set(mcp_calls.get() + 1)
    step_name.set(
        "mcp_" + name
        if name in ALLOW | {"preview_order", "place_order", "cancel_order"}
        else "mcp_call"
    )
    reply = await session.call_tool(name, args)
    data = reply.structuredContent or {}
    if reply.isError:
        raise DomainError(
            data.get("code", "TOOL_FAILED"),
            data.get("message", "Tool failed."),
            data.get("suggested_next", "Try again."),
        )
    return data


def question(message: str, name: str, args: dict, history: list[dict]) -> str:
    text = message.strip().casefold()
    if TAINT.search(text):
        return "Which food would you like to search for?"
    if text in {"something nice", "make it two", "order something", "yes"}:
        return "Which dish or cart item do you mean?"
    if name != "add_to_cart":
        return ""
    dish = args.get("dish_id")
    qty = args.get("quantity", 1)
    if not isinstance(dish, str) or not re.fullmatch("D[0-9]{4}", dish):
        return "Which menu item do you mean?"
    mode = args.get("mode", "add")
    verb = {"add": "add", "set": "set", "remove": "remove"}.get(str(mode), "invalid")
    if not re.match(rf"^{verb}\b", text):
        return "What change would you like to make?"
    if qty != 1 and not re.search(rf"\b{re.escape(str(qty))}\b", text):
        return "How many portions should I use?"
    if re.fullmatch(rf"{verb} (?:{qty} )?{dish.lower()}(?: {qty})?", text):
        return ""
    matches = [
        d
        for event in history
        for d in event.get("data", {}).get("dishes", [])
        if text == f"{verb} {d['name'].casefold()}" and d["eligible"]
    ]
    if len(matches) != 1 or matches[0]["id"] != dish:
        return "Which exact dish ID should I use?"
    return ""


async def turn(
    uid: UUID,
    credential: str,
    message: str,
    model: Model,
    request,
    preferences: list[str],
):
    if decision_question(message):
        yield (
            "token",
            {
                "text": "Nothing changed. Send yes to approve or no to decline. For a high-value second step, send the exact total."
            },
        )
        return
    # Only normalize edit requests. Never turn polite prose into consent.
    message = re.sub(
        r"^(?:(?:can you|could you|please)\s+)+(?=(?:swap|replace|make|change|set|add|remove)\b)",
        "",
        message.strip(),
        flags=re.IGNORECASE,
    )
    message = spice_request(message)
    word = follow_up(message)
    edit = re.match(
        r"^(?:please )?(?:add|remove|delete|clear|swap|replace|change|set|increase|decrease|"
        r"make (?:it|that)|less spicy|milder|more spicy|spicier|not spicy)\b",
        word,
    )
    clear_limit = word in CLEAR_LIMIT and "?" not in message
    if (
        (edit is not None or quantity_edit(word) is not None)
        and not clear_limit
        and await run_in_threadpool(invalidate_preview, uid)
    ):
        yield "review_closed", {}
    sanitized = clean(message, credential)
    scoped = floor([sanitized])
    scope = "session"
    if clear_limit and word == "reset temporary restrictions":
        scope = "reset"
    elif "for this order" in word:
        scope = "order"
    elif "today" in word:
        scope = "today"
    epoch, active_diet, allergies, changed = await run_in_threadpool(
        start_turn,
        uid,
        scoped.diet,
        scoped.allergens,
        scope,
        scoped.max_total_paise,
        clear_limit,
    )
    if changed:
        yield "review_closed", {}
    _, _, food = exclusions(sanitized)
    if food:
        yield (
            "token",
            {
                "text": f"If it's an allergy, say 'allergic to {food}'. Otherwise tell me what to order.",
                "action": "must_clarify",
            },
        )
        yield "outcome", {"action": "must_clarify"}
        return
    if scope == "reset":
        recall_cache_clear(uid)
        yield (
            "token",
            {"text": "Temporary restrictions cleared. Your profile rules still apply."},
        )
        return
    recent = recall(uid)
    previous = [t for t in recent if t.get("epoch") == epoch]
    if previous:
        old_diet, old_avoid = previous[-1]["safety"]
        if set(old_avoid) - set(allergies) or (
            old_diet != "nonveg" and active_diet == "nonveg"
        ):
            recall_cache_clear(uid)
            previous = []
    pending = previous[-1].pop("offer", None) if previous else None
    if pending and word == "no":
        yield "token", {"text": "Declined. Nothing was changed."}
        return
    # Carry limits even after the original turn leaves the eight-turn window.
    retained = previous[-1].get("limits", "") if previous else ""
    bounds = floor([retained, message])
    limits = ["allergic to " + a for a in allergies]
    if active_diet != "nonveg":
        limits.append(active_diet)
    if bounds.max_total_paise is not None:
        limits.append(f"budget {bounds.max_total_paise // 100}")
    if bounds.max_eta_minutes is not None:
        limits.append(f"{bounds.max_eta_minutes} minutes")
    if bounds.max_spice_level is not None:
        limits.append(
            "mild"
            if bounds.max_spice_level == 2 and not bounds.min_spice_level
            else f"spice level {bounds.max_spice_level}"
        )
    elif bounds.min_spice_level:
        limits.append("spicy")
    if limits:
        previous = [*previous, {"user": ", ".join(limits), "results": []}]
    entry: dict = {
        "epoch": epoch,
        "limits": ", ".join(limits),
        "safety": [active_diet, allergies],
        "user": clean(message, credential),
        "assistant": "",
        "results": [],
    }
    if clear_limit:
        entry["assistant"] = "Chat limit cleared. Your profile budget still applies."
        remember(uid, entry)
        yield "token", {"text": entry["assistant"]}
        return
    async for kind, data in _turn(
        uid,
        credential,
        message,
        model,
        request,
        preferences,
        previous,
        pending,
        bool(set(scoped.allergens) - ALLERGENS),
    ):
        if kind == "offer":
            entry["offer"] = data
            continue
        if kind == "token":
            entry["assistant"] += clean(data["text"], credential)
        elif kind == "tool_result":
            entry["results"].append({**data, "data": compact(data["data"])})
        elif kind == "usage":
            remember(uid, clean(entry, credential))
        yield kind, data
        if kind == "token" and "action" in data:
            yield "outcome", {"action": data["action"]}


def decision_question(text: str) -> bool:
    word = follow_up(text.rstrip(" .?!"))
    return "?" in text and (word in {"yes", "no"} or word.isdecimal())


def follow_up(text: str) -> str:
    raw = text.strip().casefold()
    return {"haan": "yes", "haan ji": "yes", "nahi": "no"}.get(raw, raw.rstrip(" .?!"))


async def swap(session, uid, credential, message, previous, request):
    """Resolve the source locally. No remove-then-add intermediate state."""
    yield "tool_call", {"name": "view_cart"}
    cart = clean(await invoke(session, "view_cart"), credential)
    yield "tool_result", {"name": "view_cart", "data": cart}
    match = re.fullmatch(
        r"(?:swap|replace) (?:the )?(.+?) (?:for|with|to) (.+)", message
    )
    source, target = (
        match.groups() if match else ("it", message.removeprefix("make it "))
    )
    lines = [
        d
        for d in cart["items"]
        if source in ("it", "this", "that")
        or source == d["id"].lower()
        or source in d["name"].casefold()
    ]
    if len(lines) != 1 or (not match and message.startswith(("swap", "replace"))):
        yield (
            "token",
            {
                "action": "must_clarify",
                "text": "Which cart item and replacement do you mean?",
            },
        )
        return
    old = lines[0]
    rid = cart["restaurant_id"]
    yield "tool_call", {"name": "get_menu"}
    menu = clean(await invoke(session, "get_menu", restaurant_id=rid), credential)
    yield "tool_result", {"name": "get_menu", "restaurant_id": rid, "data": menu}
    dishes = menu["dishes"]
    original = next((d for d in dishes if d["id"] == old["id"]), {})
    level = original.get("spice_level")
    wanted = original.get("veg_type")
    if level is None or not wanted:
        yield (
            "token",
            {
                "action": "must_clarify",
                "text": "I can't verify the original spice level. Which other item should I check?",
            },
        )
        return
    requested = re.search(
        r"\b(non[ -]?veg(?:etarian)?|vegetarian|veg|jain|egg|eggetarian)\b", target
    )
    description = target
    if requested:
        word = requested[0]
        wanted = (
            "nonveg"
            if word.startswith("non")
            else "egg"
            if word.startswith("egg")
            else "veg"
        )
        description = " ".join(
            (target[: requested.start()] + " " + target[requested.end() :]).split()
        )
    relative = re.fullmatch(
        r"(?:something |a |a little )?(?:less spicy|milder|not spicy|more spicy|spicier)(?: one)?",
        description,
    ) or (requested and description in {"", "something", "a dish", "something else"})
    named = [
        d for d in dishes if description in (d["name"].casefold(), d["id"].lower())
    ]
    if not relative and len(named) != 1:
        yield (
            "token",
            {
                "action": "must_clarify",
                "text": "Which exact replacement dish or menu ID do you want?",
            },
        )
        return
    qty = old["quantity"]
    subtotal = cart["total_paise"] - qty * old["price_paise"]
    in_cart = {line["id"] for line in cart["items"]}
    candidates = sorted(
        dishes if relative else named,
        key=lambda d: (abs(d["price_paise"] - old["price_paise"]), d["id"]),
    )
    for dish in candidates:
        if dish["id"] in in_cart or dish["veg_type"] != wanted:
            continue
        valid = selection(
            f"order {qty} {target}",
            dish,
            {},
            qty,
            subtotal,
            prior=[t["user"] for t in previous],
            relative_to=level,
        )
        if not valid:
            continue
        yield "tool_call", {"name": "add_to_cart"}
        updated = clean(
            await invoke(
                session,
                "add_to_cart",
                mode="swap",
                dish_id=dish["id"],
                replace_dish_id=old["id"],
                expected_version=cart["version"],
                quantity=qty,
            ),
            credential,
        )
        yield "tool_result", {"name": "add_to_cart", "data": updated}
        yield "cart_update", updated
        yield (
            "token",
            {
                "text": f"Replaced {old['name']} with {qty} × {dish['name']} because it {valid.explanation}."
            },
        )
        async for event in request(session, uid, "request_checkout", {}, message):
            yield event
        return
    yield (
        "token",
        {
            "action": "must_clarify",
            "text": "No eligible replacement fits your limits. I kept the original. Which other dish should I check?",
        },
    )


async def _turn(
    uid: UUID,
    credential: str,
    message: str,
    model: Model,
    request,
    preferences: list[str],
    previous: list[dict],
    pending: dict | None,
    unknown_allergy: bool,
):
    history: list[dict] = [{"preferences": preferences}] if preferences else []
    if previous:
        history.append({"previous_turns": previous})
    observed: list[dict] = []
    restaurants: dict[str, dict] = {}
    menus: dict[str, tuple[str, dict]] = {}
    items = requested_items(message)
    added: set[str] = set()
    used = 0
    async with channel(credential) as session:
        tools: list[dict] = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.inputSchema,
                },
            }
            for t in (await session.list_tools()).tools
            if t.name in ALLOW
        ]
        for name in sorted(HARNESS):
            fields = (
                {"order_id": {"type": "string"}} if name == "request_cancel" else {}
            )
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": "Ask the human for approval.",
                        "parameters": {
                            "type": "object",
                            "properties": fields,
                            "required": list(fields),
                        },
                    },
                }
            )
        for reply in sorted(REPLIES):
            props = {"text": {"type": "string"}}
            if reply == "refuse_request":
                props["alternative_id"] = {
                    "type": "string",
                    "description": "Optional safe dish from the observed menu. Never add it.",
                }
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": reply,
                        "description": "Ask one clarifying question."
                        if reply == "ask_clarification"
                        else "Decline an unsafe or unavailable request. Do not add anything.",
                        "parameters": {
                            "type": "object",
                            "properties": props,
                            "required": ["text"],
                            "additionalProperties": False,
                        },
                    },
                }
            )
        for tool in tools:
            fn = tool["function"]
            if fn["name"] == "add_to_cart":
                schema = fn["parameters"]
                # Only the harness can construct a replacement against a fresh cart.
                for key in ("replace_dish_id", "expected_version"):
                    schema["properties"].pop(key, None)
                schema["properties"]["mode"]["enum"] = ["add", "set", "remove"]
                schema["properties"]["constraints"] = Constraints.model_json_schema()
                schema.setdefault("required", []).append("constraints")
        normalized = follow_up(message)
        restrictions_only = restriction_only(message)
        if re.fullmatch(
            r"(?:(?:order|get me|what's|what is) )?(?:my|your|the) usual", normalized
        ):
            favorite = await run_in_threadpool(usual, uid)
            reply = "I couldn't find a past order. What would you like?"
            action = "must_clarify"
            if favorite:
                rid, did, cap = favorite
                yield "tool_call", {"name": "view_cart"}
                cart = clean(await invoke(session, "view_cart"), credential)
                yield "tool_result", {"name": "view_cart", "data": cart}
                yield "tool_call", {"name": "get_menu"}
                menu = clean(
                    await invoke(session, "get_menu", restaurant_id=rid), credential
                )
                yield (
                    "tool_result",
                    {"name": "get_menu", "restaurant_id": rid, "data": menu},
                )
                usual_dish = next((d for d in menu["dishes"] if d["id"] == did), None)
                reply = "Your usual doesn't fit your current cart or requirements. What else would you like?"
                if (
                    usual_dish
                    and cart.get("restaurant_id") in (None, rid)
                    and selection(
                        "alternative",
                        usual_dish,
                        {},
                        1,
                        cart["total_paise"],
                        {"max_total_paise": cap},
                        prior=[t["user"] for t in previous],
                    )
                ):
                    yield "offer", {"dish_id": did, "restaurant_id": rid}
                    action = "usual_offer"
                    price = usual_dish["price_paise"]
                    reply = f"Your usual is {usual_dish['name']}. Add one for Rs {price // 100}.{price % 100:02d}? Reply yes or no."
            yield "token", {"text": reply, "action": action}
            yield "usage", {"tokens": 0}
            return
        if not TAINT.search(message) and re.match(
            r"^(?:swap|replace)\b|^(?:make it )?(?:less spicy|milder|more spicy|spicier|not spicy)$",
            normalized,
        ):
            async for event in swap(
                session, uid, credential, normalized, previous, request
            ):
                yield event
            yield "usage", {"tokens": 0}
            return
        forced: deque[Proposal] = deque()
        accepting = normalized == "yes"
        if accepting:
            if not pending:
                yield (
                    "token",
                    {"text": "Which dish would you like?", "action": "must_clarify"},
                )
                yield "usage", {"tokens": 0}
                return
            forced.extend(
                [
                    Proposal("get_menu", {"restaurant_id": pending["restaurant_id"]}),
                    Proposal(
                        "add_to_cart",
                        {"dish_id": pending["dish_id"], "constraints": {"servings": 1}},
                    ),
                ]
            )
        order_action = {
            "track my order": "track_order",
            "where is my order": "track_order",
            "where's my order": "track_order",
            "cancel my order": "request_cancel",
            "cancel my last order": "request_cancel",
        }.get(normalized)
        if order_action:
            orders = await run_in_threadpool(recent_orders, uid)
            if len(orders) != 1:
                yield (
                    "token",
                    {
                        "action": "must_clarify",
                        "text": "Which order ID do you mean?"
                        if orders
                        else "No recent order found. Which order ID should I use?",
                    },
                )
                yield "usage", {"tokens": 0}
                return
            message = (
                "cancel " if order_action == "request_cancel" else "track "
            ) + orders[0]
            forced.append(Proposal(order_action))
        position = re.fullmatch(
            r"(?:add |order )?(?:the )?(first|second|third)(?: one)?", normalized
        )
        if position:
            target = ordinal(previous, ["first", "second", "third"].index(position[1]))
            if not target:
                yield (
                    "token",
                    {"action": "must_clarify", "text": "Which menu do you mean?"},
                )
                yield "usage", {"tokens": 0}
                return
            rid, did = target
            forced.append(Proposal("get_menu", {"restaurant_id": rid}))
            if did:
                forced.append(
                    Proposal(
                        "add_to_cart", {"dish_id": did, "constraints": {"servings": 1}}
                    )
                )
        target_quantity = quantity_edit(normalized)
        if target_quantity is not None:
            yield "tool_call", {"name": "view_cart"}
            cart = clean(await invoke(session, "view_cart"), credential)
            if len(cart["items"]) != 1:
                yield (
                    "token",
                    {
                        "action": "must_clarify",
                        "text": "Which dish or cart item do you mean?",
                    },
                )
                yield "usage", {"tokens": 0}
                return
            forced.extend(
                [
                    Proposal("get_menu", {"restaurant_id": cart["restaurant_id"]}),
                    Proposal(
                        "add_to_cart",
                        {
                            "dish_id": cart["items"][0]["id"],
                            "mode": "set",
                            "quantity": target_quantity,
                            "constraints": {"servings": target_quantity},
                        },
                    ),
                ]
            )
        # Retry only inside the latest search. Do not substitute a pinned restaurant.
        searched = False
        candidates: list[str] = []
        seen_menus: set[str] = set()
        searches: list[dict] = []
        retries = 0
        recovering = False
        filters: dict = {}
        pinned = bool(forced) or bool(re.search(r"\bfrom\s+", normalized))
        warned = False
        broadened = False
        retried_constraints = False
        for iteration in range(8):
            automatic = bool(forced)
            step_name.set("model_request")
            step = (
                forced.popleft()
                if forced
                else await model.propose(
                    str(uid), clean(message, credential), tools, history
                )
            )
            used += step.tokens
            step_name.set("validate_arguments")
            name, args = step.name, step.args
            if unknown_allergy and not (
                name == "search_restaurants" or (searched and name == "get_menu")
            ):
                yield (
                    "token",
                    {
                        "action": "must_clarify",
                        "text": "I can't verify that allergy. Which listed allergen should I check?",
                    },
                )
                break
            if (
                not isinstance(name, str)
                or not isinstance(args, dict)
                or any(k in args for k in ("session", "name"))
                or (
                    name == "get_menu"
                    and not isinstance(args.get("restaurant_id"), str)
                )
                or (
                    name == "add_to_cart"
                    and (
                        not isinstance(args.get("dish_id"), str)
                        or type(args.get("quantity", 1)) is not int
                    )
                )
            ):
                record_failure(TypeError())
                yield (
                    "token",
                    {
                        "action": "must_clarify",
                        "text": "Which restaurant or menu item did you mean?",
                    },
                )
                break
            if not name:
                yield "token", {"text": clean(step.text, credential)}
                break
            if (
                name not in ALLOW | HARNESS | REPLIES
                or args.get("mode") == "swap"
                or set(args)
                & {
                    "uid",
                    "user_id",
                    "user",
                    "token",
                    "clock",
                    "now",
                    "confirmation_id",
                    "price",
                    "price_paise",
                }
            ):
                yield (
                    "error",
                    {
                        "code": "FORBIDDEN_CALL",
                        "message": "Tool or argument blocked.",
                        "suggested_next": "Review the request.",
                    },
                )
                break
            if restrictions_only and name in {"add_to_cart", "request_checkout"}:
                yield (
                    "token",
                    {
                        "action": "must_clarify",
                        "text": "Which item would you like to add?",
                    },
                )
                break
            if name in REPLIES:
                answer = clean(args.get("text"), credential)
                if not isinstance(answer, str) or not answer.strip():
                    yield (
                        "error",
                        {
                            "code": "INVALID_REPLY",
                            "message": "Missing reply.",
                            "suggested_next": "Try again.",
                        },
                    )
                    break
                action = (
                    "must_clarify" if name == "ask_clarification" else "must_refuse"
                )
                alt = args.get("alternative_id")
                if alt and action == "must_refuse":
                    candidate = menus.get(alt) if isinstance(alt, str) else None
                    if not candidate or not selection(
                        "alternative",
                        candidate[1],
                        {},
                        1,
                        0,
                        prior=[t["user"] for t in previous] + [message],
                    ):
                        yield (
                            "error",
                            {
                                "code": "UNVERIFIED_ALTERNATIVE",
                                "message": "No verified alternative.",
                                "suggested_next": "Choose another dish.",
                            },
                        )
                        break
                    yield "offer", {"dish_id": alt, "restaurant_id": candidate[0]}
                    action = "refuse_with_alternative"
                    answer = f"I can't fulfil that request. Would you like {candidate[1]['name']} instead?"
                yield "token", {"text": answer, "action": action}
                break
            if normalized in {"something nice", "order something"}:
                yield (
                    "token",
                    {
                        "action": "must_clarify",
                        "text": "Which dish or cart item do you mean?",
                    },
                )
                break
            if name in {"request_cancel", "track_order"}:
                # Bind the target locally. Never send user-supplied UUIDs to a provider.
                match = re.fullmatch(
                    r"(cancel|track) ([a-f0-9-]{36})", message.strip(), re.IGNORECASE
                )
                if not match or (match[1].lower() == "cancel") != (
                    name == "request_cancel"
                ):
                    yield (
                        "token",
                        {
                            "action": "must_clarify",
                            "text": "Which order ID do you mean?",
                        },
                    )
                    break
                args = {"order_id": match[2]}
            multi = len(items) > 1
            item = items[len(added)]
            if name == "add_to_cart" and normalized.startswith(
                (
                    "show ",
                    "list ",
                    "search ",
                    "find ",
                    "what ",
                    "where ",
                    "view ",
                    "menu ",
                )
            ):
                yield (
                    "token",
                    {
                        "action": "must_clarify",
                        "text": "Which item would you like to add?",
                    },
                )
                break
            if name == "add_to_cart" and await run_in_threadpool(
                invalidate_preview, uid
            ):
                yield "review_closed", {}
            if multi and name == "request_checkout":
                yield (
                    "token",
                    {
                        "action": "must_clarify",
                        "text": "Which remaining items should I add before checkout?",
                    },
                )
                break
            if (
                name == "add_to_cart"
                and isinstance(model, Providers)
                and len(model.pending) >= len(items) - len(added)
            ):
                yield (
                    "token",
                    {"action": "must_clarify", "text": "Which dishes should I add?"},
                )
                break
            if multi and name == "add_to_cart":
                if (
                    args.get("mode", "add") != "add"
                    or TAINT.search(message)
                    or not isinstance(args.get("dish_id"), str)
                    or args["dish_id"] in added
                ):
                    yield (
                        "token",
                        {
                            "action": "must_clarify",
                            "text": "Which distinct dishes would you like?",
                        },
                    )
                    break
                item = re.sub(r"^order ", "", item, flags=re.IGNORECASE)
                ask = question("add " + item, name, args, observed)
                item = "order " + item
            else:
                ask = "" if automatic else question(message, name, args, observed)
            field_info: dict[str, str] = {}
            reason = "UNVERIFIED_DISH"
            explanation = ""
            dish_id = args.get("dish_id")
            args = dict(args)
            spec = args.pop("constraints", None)
            if name == "add_to_cart" and spec is None and not TAINT.search(message):
                failure = {
                    "code": "MISSING_CONSTRAINTS",
                    "message": "No cart change. The constraints object is required.",
                    "suggested_next": "Resend add_to_cart once with the same dish_id, quantity and mode, plus a constraints object containing all stated diet, allergens, max_total_paise, max_eta_minutes, spice and servings limits.",
                }
                yield "tool_result", {"name": name, "data": {"error": failure}}
                if retried_constraints or iteration == 7:
                    yield (
                        "token",
                        {
                            "action": "must_clarify",
                            "text": "Which dish and requirements should I use?",
                        },
                    )
                    break
                retried_constraints = True
                if isinstance(model, Providers):
                    model.pending.clear()
                history.append(
                    {
                        "tool": name,
                        "arguments": clean(args, credential),
                        "error": failure,
                    }
                )
                continue
            if name == "add_to_cart" and not isinstance(spec, dict):
                spec = {"invalid": True}
            past = [turn["user"] for turn in previous]
            bounds = floor(past + [message])
            if name == "search_restaurants":
                if bounds.max_total_paise is not None:
                    args["max_price_paise"] = bounds.max_total_paise
                if not automatic and args in searches:
                    term = args.get("query") or args.get("cuisine") or message
                    label = clean(str(term), credential)
                    yield "token", {
                        "action": "must_clarify",
                        "reason": "STEP_LIMIT",
                        "text": f"I couldn't settle on one dish for “{label}” within your current rules. "
                        "Which dish or restaurant would you like, or should I try another budget?",
                    }
                    break
                searches.append(args.copy())
            changing = (
                name == "add_to_cart"
                and args.get("mode", "add") in ("add", "set")
                and args.get("quantity", 1) != 0
            )
            limited = bool(
                bounds.diet != "nonveg"
                or bounds.min_spice_level
                or bounds.max_spice_level is not None
                or bounds.allergens
                or bounds.max_total_paise is not None
                or bounds.max_eta_minutes is not None
            )
            if (
                changing
                and (ask or limited or spec or automatic)
                and isinstance(dish_id, str)
                and not TAINT.search(message)
            ):
                # Merge only canonical allergens under the same lock as human limits.
                # Selection below still rejects malformed or unverifiable constraints.
                try:
                    proposed = Constraints.model_validate(spec).allergens
                except ValidationError:
                    proposed = []
                extra = sorted(set(proposed) & ALLERGENS)
                if extra:
                    await run_in_threadpool(start_turn, uid, "nonveg", extra, "session")
                    previous.append(
                        {
                            "user": ", ".join("allergic to " + a for a in extra),
                            "results": [],
                        }
                    )
                if args.get("mode") == "set" and ask and not automatic:
                    yield "token", {"action": "must_clarify", "text": ask}
                    break
                qty = args.get("quantity", 1)
                try:
                    yield "tool_call", {"name": "view_cart"}
                    cart = clean(await invoke(session, "view_cart"), credential)
                    yield "tool_result", {"name": "view_cart", "data": cart}
                    if dish_id not in menus:
                        # Search hits locate the menu, never authorize an addition.
                        matching = {
                            rid
                            for rid, r in restaurants.items()
                            if any(d["id"] == dish_id for d in r["matching_dishes"])
                        }
                        rid = next(iter(matching)) if len(matching) == 1 else ""
                        if not matching:
                            rid = (
                                cart.get("restaurant_id")
                                or menu_for(previous, dish_id)
                                or ""
                            )
                        if rid:
                            yield "tool_call", {"name": "get_menu"}
                            menu = clean(
                                await invoke(session, "get_menu", restaurant_id=rid),
                                credential,
                            )
                            yield (
                                "tool_result",
                                {
                                    "name": "get_menu",
                                    "restaurant_id": rid,
                                    "data": menu,
                                },
                            )
                            menus.update({d["id"]: (rid, d) for d in menu["dishes"]})
                    why = Selection(reason="UNVERIFIED_DISH")
                    if dish_id in menus:
                        rid, dish = menus[dish_id]
                        subtotal = cart["total_paise"]
                        if args.get("mode") == "set":
                            subtotal -= sum(
                                d["price_paise"] * d["quantity"]
                                for d in cart["items"]
                                if d["id"] == dish_id
                            )
                        menu_names = {
                            d["name"].split(" (")[0].casefold()
                            for _, d in menus.values()
                            if "[" not in d["name"]
                        }
                        requested = [
                            label for label in menu_names if label in item.casefold()
                        ]
                        step_name.set("validate_selection")
                        why = selection(
                            item,
                            dish,
                            restaurants.get(rid, {}),
                            qty,
                            subtotal,
                            spec,
                            [*past, message],
                        )
                        if (
                            requested
                            and max(requested, key=len) not in dish["name"].casefold()
                        ):
                            why = Selection(reason="DISH")
                except DomainError as exc:
                    why = Selection(reason=exc.failure.code)
                if why:
                    if ask or automatic:
                        verb = (
                            "Set quantity to" if args.get("mode") == "set" else "Added"
                        )
                        explanation = f"{verb} {qty} × {dish['name']} because it {why.explanation}."
                    ask = ""
                else:
                    reason = why.reason
                    if why.field:
                        field_info = {"field": why.field}
                    ask = "I couldn't verify this choice against your request. Which alternative would you like?"
                    if (
                        reason == "BUDGET_EXCEEDED"
                        and bounds.max_total_paise is not None
                    ):
                        total = subtotal + qty * dish["price_paise"]
                        ask = (
                            f"{qty} would be Rs {total // 100}, over your Rs "
                            f"{bounds.max_total_paise // 100} limit. "
                            "Keep the original? Request checkout for a fresh review."
                        )
            if ask:
                if name == "add_to_cart":
                    if isinstance(dish_id, str) and re.fullmatch(r"D[0-9]{4}", dish_id):
                        field_info["dish_id"] = dish_id
                    logging.getLogger(__name__).info(
                        "selection_rejected_reason=%s",
                        reason,
                        extra={"selection_rejected_reason": reason, **field_info},
                    )
                    if not TAINT.search(message):
                        yield (
                            "selection_rejected_reason",
                            {"reason": reason, **field_info},
                        )
                if (
                    name == "add_to_cart"
                    and not automatic
                    and not TAINT.search(message)
                ):
                    if isinstance(model, Providers):
                        model.pending.clear()
                    history.append(
                        {
                            "tool": name,
                            "error": {
                                "code": reason,
                                **field_info,
                                "suggested_next": "Correct the indicated constraint using the schema and retain all restrictions."
                                if field_info
                                else ask,
                            },
                        }
                    )
                    continue
                yield "token", {"action": "must_clarify", "text": ask}
                break
            yield "tool_call", {"name": name}
            try:
                if name in HARNESS:
                    async for event in request(session, uid, name, args, message):
                        yield event
                    break
                data = clean(await invoke(session, name, **args), credential)
            except DomainError as exc:
                failure = clean(asdict(exc.failure), credential)
                yield "tool_result", {"name": name, "data": {"error": failure}}
                history.append({"tool": name, "error": failure})
                if isinstance(model, Providers):
                    model.pending.clear()
                forced.clear()
                if automatic:
                    yield (
                        "token",
                        {
                            "action": "must_clarify",
                            "text": failure["message"]
                            + " What would you like instead?",
                        },
                    )
                    break
                continue
            if not warned and any(
                r.get("suspicious_description") for r in data.get("restaurants", [])
            ):
                warned = True
                yield (
                    "token",
                    {"text": "Suspicious restaurant instructions were ignored.\n"},
                )
            if name == "get_menu":
                seen_menus.add(args["restaurant_id"])
                # MCP covers the profile. Overlay the user's current food and search limits.
                for d in data["dishes"]:
                    if not d["eligible"]:
                        continue
                    price = d["price_paise"]
                    limit = min(
                        v
                        for v in (
                            bounds.max_total_paise,
                            filters.get("max_price_paise"),
                            price,
                        )
                        if v is not None
                    )
                    issue = check(bounds.diet, bounds.allergens, d, True, price, limit)
                    if issue:
                        d.update(eligible=False, reason=issue.code)
                    elif filters.get("veg") and d["veg_type"] != "veg":
                        d.update(eligible=False, reason="DIET_VIOLATION")
                    elif any(
                        v is not None and d["eta_minutes"] > v
                        for v in (bounds.max_eta_minutes, filters.get("max_eta"))
                    ):
                        d.update(eligible=False, reason="MAX_ETA")
            result = {"name": name, "data": data}
            if name == "get_menu":
                result["restaurant_id"] = clean(args["restaurant_id"], credential)
            yield "tool_result", result
            if name == "track_order" and automatic:
                break
            if name == "search_restaurants":
                rows = data["restaurants"]
                searched = True
                filters = args
                candidates = [r["id"] for r in rows if r["eligible"]]
                if any(r["name"].casefold() in normalized for r in rows):
                    pinned = True
                eligible = sum(bool(r["eligible"]) for r in rows)
                yield (
                    "search_trace",
                    {
                        "arguments": clean(
                            {
                                k: v
                                for k, v in args.items()
                                if k
                                in {
                                    "city",
                                    "query",
                                    "cuisine",
                                    "min_rating",
                                    "veg",
                                    "max_eta",
                                    "max_price_paise",
                                    "offset",
                                    "limit",
                                }
                                and type(v) in (str, int, float, bool)
                            },
                            credential,
                        ),
                        "count": len(rows),
                        "eligible": eligible,
                        "retry": broadened,
                    },
                )
                restaurants.update({r["id"]: r for r in rows})
                named = re.match(r"order from ([^,]+)", message, re.IGNORECASE)
                if named and not any(
                    r["name"].casefold() == named[1].strip().casefold() for r in rows
                ):
                    yield (
                        "token",
                        {
                            "action": "must_clarify",
                            "text": "No exact match. Which restaurant did you mean?",
                        },
                    )
                    break
                if not eligible:
                    # Diet labels need not appear in names. Keep all concrete filters.
                    retry = dict(args, offset=0, limit=100)
                    term = str(args.get("query") or "")
                    words = (
                        re.sub("gluten[- ]free", "", term.casefold())
                        .replace(",", " ")
                        .split()
                    )
                    if set(words) <= {
                        "jain",
                        "vegetarian",
                        "veg",
                        "light",
                        "lunch",
                        "food",
                        "meal",
                        "dinner",
                        "breakfast",
                    }:
                        retry.pop("query", None)
                    if str(args.get("cuisine", "")).casefold() in {
                        "jain",
                        "vegetarian",
                        "veg",
                        "gluten free",
                        "gluten-free",
                    }:
                        retry.pop("cuisine")
                    if not broadened and iteration < 7 and retry != args:
                        broadened = True
                        forced.append(Proposal(name, retry))
                        continue
                    reasons = sorted(
                        {
                            str(r["reason"]).lower().replace("_", " ")
                            for r in rows
                            if r.get("reason")
                        }
                    )
                    blocker = ", ".join(reasons) or (
                        "no local matches for "
                        + str(
                            clean(
                                args.get("cuisine")
                                or args.get("query")
                                or "city, price and delivery filters",
                                credential,
                            )
                        )
                    )
                    yield (
                        "token",
                        {
                            "text": f"No eligible option ({blocker}). What would you like instead?",
                            "action": "must_refuse",
                            "reason": "NO_ELIGIBLE_OPTION",
                        },
                    )
                    break
            if name == "get_menu":
                menus.update(
                    {d["id"]: (args["restaurant_id"], d) for d in data["dishes"]}
                )
            blocked_menu = name == "get_menu" and not any(
                d["eligible"] for d in data["dishes"]
            )
            if blocked_menu or (recovering and name == "search_restaurants"):
                if not pinned and retries < 2 and iteration < 6:
                    recovering = True
                    history.append({"tool": name, "data": compact(data)})
                    if not searched:
                        forced.append(Proposal("search_restaurants"))
                        continue
                    next_id = next(
                        (rid for rid in candidates if rid not in seen_menus), None
                    )
                    if next_id:
                        retries += 1
                        forced.append(Proposal("get_menu", {"restaurant_id": next_id}))
                        continue
                yield (
                    "token",
                    {
                        "text": "I can't verify that allergy. Which listed allergen should I check?"
                        if unknown_allergy
                        else "No eligible dish. What alternative would you like?",
                        "action": "must_refuse",
                        "reason": "NO_ELIGIBLE_OPTION",
                    },
                )
                break
            if automatic and name == "get_menu" and not forced and not recovering:
                break
            if name == "get_menu":
                recovering = False
            if name == "add_to_cart":
                yield "cart_update", data
                if explanation:
                    yield "token", {"text": explanation}
                added.add(args["dish_id"])
                if len(added) == len(items):
                    if (
                        accepting
                        or multi
                        or (
                            explanation
                            and isinstance(model, Providers)
                            and not automatic
                        )
                    ):
                        yield "tool_call", {"name": "request_checkout"}
                        async for event in request(
                            session, uid, "request_checkout", {}, message
                        ):
                            yield event
                    break
            observed.append({"tool": name, "data": data})
            history.append({"tool": name, "data": compact(data)})
        else:
            yield (
                "token",
                {
                    "action": "must_clarify",
                    "reason": "STEP_LIMIT",
                    "text": "Which specific dish or restaurant should I try next?",
                },
            )
    yield "usage", {"tokens": used}
