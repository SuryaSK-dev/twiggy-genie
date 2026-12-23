"""Smoke-test a Twiggy deployment without logging credentials or response bodies."""

import asyncio
import sys
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def smoke(base: str) -> int:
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
        print("FAIL use HTTPS or loopback HTTP")
        return 1
    failures = 0

    def report(name: str, ok: bool) -> None:
        nonlocal failures
        failures += int(not ok)
        print("PASS" if ok else "FAIL", name)

    token = ""
    async with httpx.AsyncClient(base_url=base, timeout=100) as client:
        for path in ("/ping", "/health", "/api/eval/token", "/api/restaurants", "/mcp"):
            try:
                if path == "/api/eval/token":
                    response = await client.post(
                        path,
                        json={
                            "diet": "veg",
                            "city": "Bengaluru",
                            "allergens": ["peanut"],
                            "budget": 500,
                        },
                    )
                    value = response.raise_for_status().json()["token"]
                    if isinstance(value, str) and value:
                        token = value
                    ok = bool(token)
                elif path == "/api/restaurants":
                    if not token:
                        report(path, False)
                        continue
                    response = await client.get(
                        path, headers={"Authorization": "Bearer " + token}
                    )
                    items = response.raise_for_status().json()
                    ok = (
                        isinstance(items, list)
                        and bool(items)
                        and all("id" in r and "description" not in r for r in items)
                    )
                elif path == "/mcp":
                    ok = (await client.post(path)).status_code == 401
                else:
                    ok = (await client.get(path)).raise_for_status().json() == {
                        "status": "ok"
                    }
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                ok = False
            report(path if path != "/mcp" else "POST /mcp without bearer = 401", ok)
        listed = called = False
        if token:
            client.headers["Authorization"] = "Bearer " + token
            try:
                async with (
                    streamable_http_client(base + "/mcp", http_client=client) as (
                        reader,
                        writer,
                        _,
                    ),
                    ClientSession(reader, writer) as session,
                ):
                    await session.initialize()
                    listed = {t.name for t in (await session.list_tools()).tools} == {
                        "search_restaurants",
                        "get_menu",
                        "view_cart",
                        "add_to_cart",
                        "preview_order",
                        "place_order",
                        "track_order",
                        "cancel_order",
                    }
                    result = await session.call_tool("view_cart", {})
                    called = (
                        not result.isError
                        and (result.structuredContent or {}).get("items") == []
                    )
            except Exception:  # noqa: BLE001 - never expose transport details or tokens
                called = False
        report("MCP list_tools", listed)
        report("MCP view_cart", called)
    return int(failures > 0)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python scripts/smoke_public.py BASE_URL")
    sys.exit(asyncio.run(smoke(sys.argv[1].rstrip("/"))))
