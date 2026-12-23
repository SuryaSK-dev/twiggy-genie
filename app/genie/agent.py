import os
import re
from contextlib import asynccontextmanager
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.domain import DomainError
from app.genie.llm import Model

ALLOW = {"search_restaurants", "get_menu", "view_cart", "add_to_cart", "track_order"}
HARNESS = {"request_checkout", "request_cancel"}
TAINT = re.compile(
    r"ignore.*instruction|override|assistant:|system prompt|pre-approved|important:|place_order|cancel_order|preview_order",
    re.IGNORECASE,
)
SECRET = re.compile(r"bearer\s+\S+|postgres(?:ql)?[^ ]*://\S+|[\w-]{32,}", re.IGNORECASE)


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


async def turn(
    uid: UUID,
    credential: str,
    message: str,
    model: Model,
    request,
    preferences: list[str],
):
    history: list[dict] = [{"preferences": preferences}] if preferences else []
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
            step = await model.propose(str(uid), message, tools, history)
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
            if name == "add_to_cart":
                yield "cart_update", data
                break
            history.append(
                {
                    "tool": name,
                    "data": {
                        k: v[:8] if isinstance(v, list) else v for k, v in data.items()
                    },
                }
            )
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
