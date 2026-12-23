"""Run only against a Twiggy simulator. Creates and cancels one test order."""

import asyncio
import sys
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def flow(base: str) -> int:
    step = "BASE_URL"
    try:
        parsed = urlsplit(base)
        if (
            not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or not (
                parsed.scheme == "https"
                or (
                    parsed.scheme == "http"
                    and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
                )
            )
        ):
            raise ValueError
        async with httpx.AsyncClient(timeout=100) as client:
            step = "eval token"
            response = await client.post(
                base + "/api/eval/token",
                json={
                    "diet": "veg",
                    "city": "Bengaluru",
                    "allergens": ["peanut"],
                    "budget": 500,
                },
            )
            client.headers["Authorization"] = (
                "Bearer " + response.raise_for_status().json()["token"]
            )
            print("PASS", step)
            step = "MCP initialize"
            async with (
                streamable_http_client(base + "/mcp", http_client=client) as (
                    reader,
                    writer,
                    _,
                ),
                ClientSession(reader, writer) as session,
            ):
                await session.initialize()

                async def call(name: str, **params) -> dict:
                    nonlocal step
                    step = name
                    result = await session.call_tool(name, params)
                    if result.isError or result.structuredContent is None:
                        raise ValueError
                    print("PASS", name)
                    return result.structuredContent

                restaurants = await call("search_restaurants")
                rid = next(r["id"] for r in restaurants["restaurants"] if r["eligible"])
                menu = await call("get_menu", restaurant_id=rid)
                dish = next(d for d in menu["dishes"] if d["eligible"])
                await call("add_to_cart", dish_id=dish["id"])
                cart = await call("view_cart")
                preview = await call("preview_order")
                step = "simulated approval"
                if not (
                    cart["items"] == preview["items"]
                    and len(cart["items"]) == 1
                    and cart["items"][0]["id"] == dish["id"]
                    and cart["total_paise"]
                    == preview["total_paise"]
                    == dish["price_paise"]
                    <= 50000
                    and not preview["requires_extra_confirmation"]
                ):
                    raise ValueError
                order = await call(
                    "place_order", confirmation_id=preview["confirmation_id"]
                )
                await call("track_order", order_id=order["order_id"])
                cancelled = await call("cancel_order", order_id=order["order_id"])
                if cancelled["status"] != "CANCELLED":
                    raise ValueError
    except Exception:  # noqa: BLE001 - suppress sensitive transport errors
        print("FAIL", step)
        return 1
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python scripts/smoke_flow.py BASE_URL")
    sys.exit(asyncio.run(flow(sys.argv[1].rstrip("/"))))
