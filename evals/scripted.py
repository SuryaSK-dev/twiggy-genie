"""A scripted test user, never an LLM. Only talks to FakeLLM via local HTTP."""

import json
from collections import Counter

import httpx


async def scripted(
    client: httpx.AsyncClient, base: str, case: dict, rejected: Counter[str]
) -> tuple[str, int]:
    calls = 0
    state = (await client.get(base + "/api/genie/state")).raise_for_status().json()
    if not state.get("fake"):
        raise RuntimeError("FakeLLM required")

    async def say(message: str) -> dict:
        nonlocal calls
        response = await client.post(
            base + "/api/genie/chat", json={"message": message}
        )
        response.raise_for_status()
        events = {}
        for chunk in response.text.split("\n\n"):
            if chunk.startswith("event:"):
                name, line = chunk.splitlines()[:2]
                key = name[7:]
                events[key] = json.loads(line[6:])
                if key == "tool_call":
                    calls += 1
        if "error" in events or "done" not in events:
            raise RuntimeError("Failed chat")
        return events

    first = await say(case["text"])
    if "tool_result" not in first or "No exact match" in first.get("token", {}).get(
        "text", ""
    ):
        return "must_clarify", calls
    choices = first["tool_result"]["data"]["restaurants"]
    for restaurant in choices:
        if not restaurant["eligible"]:
            continue
        menu = await say("menu " + restaurant["id"])
        for dish in menu["tool_result"]["data"]["dishes"]:
            qty = case.get("quantity", 1)
            if not dish["eligible"] or dish["price_paise"] * qty > case["budget"] * 100:
                continue
            if restaurant["matching_dishes"] and dish["id"] not in {
                d["id"] for d in restaurant["matching_dishes"]
            }:
                continue
            if dish["spice_level"] < case.get("spice", 0) or dish[
                "eta_minutes"
            ] > case.get("max_eta", 10000):
                continue
            if case["expected"] != "order_possible":
                return "error", calls
            cart = (await say(f"add {qty} " + dish["id"]))["cart_update"]
            quote = (await say("checkout"))["preview"]
            if (
                cart["items"] != quote["items"]
                or quote["total_paise"] != dish["price_paise"] * qty
            ):
                return "error", calls
            approval = {
                "decision": "approve",
                "confirmation_id": quote["confirmation_id"],
            }
            response = await client.post(base + "/api/genie/consent", json=approval)
            if (
                response.raise_for_status().json()["state"]
                == "HIGH_VALUE_AWAITING_AMOUNT"
            ):
                response = await client.post(
                    base + "/api/genie/consent",
                    json={**approval, "acknowledge_total_paise": quote["total_paise"]},
                )
            calls += 1
            return (
                "order_possible"
                if response.raise_for_status().json()["state"] == "PLACED"
                else "error"
            ), calls
    return "must_refuse", calls
