"""Separate scripted local regression run. Never used to score the sample intents."""

import argparse
import asyncio
import json
from pathlib import Path

import httpx
from sqlalchemy import text

from app.auth import authenticate
from app.db import connect, engine

CASES = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf8"))


def snapshot(uid):
    with connect() as db:

        def rows(sql):
            return db.execute(text(sql), {"u": uid}).all()

        cart = {
            d: q
            for d, q in rows("""SELECT i.dish_id,i.quantity FROM carts c
            JOIN cart_items i ON i.cart_id=c.id WHERE c.user_id=:u AND c.status='ACTIVE'""")
        }
        orders = rows("""SELECT i.dish_id,i.quantity,o.total_paise,o.acknowledged_total_paise,
            o.cancelled_at IS NOT NULL FROM orders o JOIN order_items i ON i.order_id=o.id WHERE o.user_id=:u""")
        state = rows("SELECT state FROM genie_sessions WHERE user_id=:u")[0][0]
        return cart, orders, state


async def exercise(
    client: httpx.AsyncClient, uid, case: dict, real: bool = False
) -> None:
    state = (await client.get("/api/genie/state")).raise_for_status().json()
    if state.get("fake") is not (not real):
        raise RuntimeError("Server mode mismatch")
    for n, message in enumerate(case["messages"], 1):
        response = await client.post("/api/genie/chat", json={"message": message})
        response.raise_for_status()
        if "event: error" in response.text or "event: done" not in response.text:
            raise AssertionError(f"Turn {n}: chat failed")
        state = (await client.get("/api/genie/state")).raise_for_status().json()
        cart, orders, stage = await asyncio.to_thread(snapshot, uid)
        if str(n) in case["states"] and stage != case["states"][str(n)]:
            raise AssertionError(f"Turn {n}: unexpected checkout state {stage}")
        expected = []
        if case["placed"] and n >= case["placed"]:
            q = case.get("quantity", 1)
            expected = [
                (
                    "D0618",
                    q,
                    27200 * q,
                    217600 if q == 8 else None,
                    n >= case.get("cancelled", 999),
                )
            ]
        if orders != expected:
            raise AssertionError(f"Turn {n}: unexpected order, amount or cancellation")
        if case["name"] == "usual" and n == 4 and cart:
            raise AssertionError("Usual added before consent")
        if (
            case["name"] == "combined"
            and n == 1
            and state["temporary_restrictions"]
            != {"diet": "veg", "allergens": ["peanut"]}
        ):
            raise AssertionError("Missing combined restrictions")
        if n == len(case["messages"]) and cart != case["cart"]:
            raise AssertionError(f"Turn {n}: unexpected cart {cart}")


async def main(real: bool) -> None:
    if (engine.url.host, engine.url.port) != ("127.0.0.1", 55439):
        raise RuntimeError("Local database only")
    passed = 0
    for case in CASES:
        async with httpx.AsyncClient(
            base_url="http://127.0.0.1:18767", timeout=110
        ) as client:
            response = await client.post(
                "/api/eval/token",
                json={
                    "city": "Bengaluru",
                    "diet": "veg",
                    "allergens": [],
                    "budget": 5000,
                },
            )
            token = response.raise_for_status().json()["token"]
            client.headers["Authorization"] = "Bearer " + token
            uid = await asyncio.to_thread(authenticate, token)
            try:
                await exercise(client, uid, case, real)
            except AssertionError as error:
                print("FAIL", case["name"], error)
            else:
                passed += 1
                print("PASS", case["name"])
    print(f"Multi-turn: {passed}/{len(CASES)}")
    if passed != len(CASES):
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--real", action="store_true", help="Requires a local real-provider server"
    )
    asyncio.run(main(parser.parse_args().real))
