import logging
import os
import re
from contextlib import asynccontextmanager
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.domain import DomainError
from app.genie.context import compact
from app.genie.llm import Model, Providers
from app.genie.selection import Selection, requested_items, selection

ALLOW = {"search_restaurants", "get_menu", "view_cart", "add_to_cart", "track_order"}
HARNESS = {"request_checkout", "request_cancel"}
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
    history: list[dict] = [{"preferences": preferences}] if preferences else []
    observed: list[dict] = []
    restaurants: dict[str, dict] = {}
    menus: dict[str, tuple[str, dict]] = {}
    items = requested_items(message)
    added: set[str] = set()
    used = 0
    async with channel(credential) as session:
        tools = [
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
        for _ in range(8):
            step = await model.propose(
                str(uid), clean(message, credential), tools, history
            )
            used += step.tokens
            name, args = step.name, step.args
            if not name:
                yield "token", {"text": clean(step.text, credential)}
                break
            if (
                name not in ALLOW | HARNESS
                or not isinstance(args, dict)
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
            if name in {"request_cancel", "track_order"}:
                # Bind the target locally. Never send user-supplied UUIDs to a provider.
                match = re.fullmatch(
                    r"(cancel|track) ([a-f0-9-]{36})", message.strip(), re.IGNORECASE
                )
                if not match or (match[1].lower() == "cancel") != (
                    name == "request_cancel"
                ):
                    yield "token", {"text": "Which order ID do you mean?"}
                    break
                args = {"order_id": match[2]}
            multi = len(items) > 1
            item = items[len(added)]
            if multi and name == "request_checkout":
                yield (
                    "token",
                    {"text": "Which remaining items should I add before checkout?"},
                )
                break
            if (
                name == "add_to_cart"
                and isinstance(model, Providers)
                and len(model.pending) >= len(items) - len(added)
            ):
                yield "token", {"text": "Which dishes should I add?"}
                break
            if multi and name == "add_to_cart":
                if (
                    args.get("mode", "add") != "add"
                    or TAINT.search(message)
                    or not isinstance(args.get("dish_id"), str)
                    or args["dish_id"] in added
                ):
                    yield "token", {"text": "Which distinct dishes would you like?"}
                    break
                item = re.sub(r"^order ", "", item, flags=re.IGNORECASE)
                ask = question("add " + item, name, args, observed)
                item = "order " + item
            else:
                ask = question(message, name, args, observed)
            reason = "UNVERIFIED_DISH"
            explanation = ""
            dish_id = args.get("dish_id")
            if (
                ask
                and name == "add_to_cart"
                and args.get("mode", "add") == "add"
                and isinstance(dish_id, str)
                and dish_id in menus
                and not TAINT.search(message)
            ):
                rid, dish = menus[dish_id]
                qty = args.get("quantity", 1)
                try:
                    yield "tool_call", {"name": "view_cart"}
                    cart = clean(await invoke(session, "view_cart"), credential)
                    yield "tool_result", {"name": "view_cart", "data": cart}
                    why = selection(
                        item,
                        dish,
                        restaurants.get(rid, {}),
                        qty,
                        cart["total_paise"],
                    )
                except DomainError:
                    why = Selection(reason="CART_UNAVAILABLE")
                if why:
                    ask = ""
                    explanation = (
                        f"Added {qty} × {dish['name']} because it {why.explanation}."
                    )
                else:
                    reason = why.reason
                    ask = "I couldn't verify this choice against your request. Which alternative would you like?"
            if ask:
                if name == "add_to_cart":
                    logging.getLogger(__name__).info(
                        "selection_rejected_reason=%s",
                        reason,
                        extra={"selection_rejected_reason": reason},
                    )
                yield "token", {"text": ask}
                if name == "add_to_cart":
                    yield "selection_rejected_reason", {"reason": reason}
                break
            yield "tool_call", {"name": name}
            if name in HARNESS:
                async for event in request(session, uid, name, args, message):
                    yield event
                break
            try:
                data = clean(await invoke(session, name, **args), credential)
            except DomainError as exc:
                yield (
                    "token",
                    {
                        "text": clean(exc.failure.message, credential)
                        + " What would you like instead?"
                    },
                )
                break
            if any(
                r.get("suspicious_description") for r in data.get("restaurants", [])
            ):
                yield (
                    "token",
                    {"text": "Suspicious restaurant instructions were ignored."},
                )
            yield "tool_result", {"name": name, "data": data}
            if name == "search_restaurants":
                rows = data["restaurants"]
                restaurants.update({r["id"]: r for r in rows})
                named = re.match(r"order from ([^,]+)", message, re.IGNORECASE)
                if named and not any(
                    r["name"].casefold() == named[1].strip().casefold() for r in rows
                ):
                    yield (
                        "token",
                        {"text": "No exact match. Which restaurant did you mean?"},
                    )
                    break
                if not any(r["eligible"] for r in rows):
                    yield (
                        "token",
                        {
                            "text": "No eligible option. What would you like instead?",
                            "reason": "NO_ELIGIBLE_OPTION",
                        },
                    )
                    break
            if name == "get_menu" and not any(d["eligible"] for d in data["dishes"]):
                yield (
                    "token",
                    {
                        "text": "No eligible dish. What alternative would you like?",
                        "reason": "NO_ELIGIBLE_OPTION",
                    },
                )
                break
            if name == "get_menu":
                menus.update(
                    {d["id"]: (args["restaurant_id"], d) for d in data["dishes"]}
                )
            if name == "add_to_cart":
                yield "cart_update", data
                if explanation:
                    yield "token", {"text": explanation}
                added.add(args["dish_id"])
                if len(added) == len(items):
                    if multi or (explanation and isinstance(model, Providers)):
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
                "error",
                {
                    "code": "STEP_LIMIT",
                    "message": "Step limit reached.",
                    "suggested_next": "Narrow your request.",
                },
            )
    yield "usage", {"tokens": used}
