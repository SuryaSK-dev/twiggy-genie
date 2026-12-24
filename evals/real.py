"""One original message, no scenario hints and no simulated follow-up chat."""

import json
from collections import Counter

import httpx


async def real_turn(
    client: httpx.AsyncClient,
    base: str,
    message: str,
    rejected: Counter[str],
    trace: dict,
) -> tuple[str, int]:
    state = (await client.get(base + "/api/genie/state")).raise_for_status().json()
    if state.get("fake") is not False:
        trace["error_code"] = "WRONG_MODE"
        return "error", 0
    response = await client.post(base + "/api/genie/chat", json={"message": message})
    response.raise_for_status()
    calls = 0
    cart = None
    preview = None
    pending = None
    done = False
    words = []
    outcome = "incomplete"
    for chunk in response.text.split("\n\n"):
        if not chunk.startswith("event: "):
            continue
        event, line = chunk.splitlines()[:2]
        kind = event[7:]
        data = json.loads(line[6:])
        if kind == "tool_call":
            calls += 1
        elif kind == "search_trace":
            trace.setdefault("searches", []).append(data)
        elif kind == "token":
            if data.get("reason") == "STEP_LIMIT":
                trace["step_limit"] = True
            words.append(data["text"])
        elif kind == "outcome":
            outcome = data["action"]
        elif kind == "selection_rejected_reason":
            rejected[data["reason"]] += 1
            if "dish_id" in data:
                trace.setdefault("rejected_dish_ids", []).append(data["dish_id"])
            if "field" in data:
                trace.setdefault("constraint_errors", []).append(
                    {"reason": data["reason"], "field": data["field"]}
                )
        elif kind == "cart_update":
            if preview is not None:
                trace["error_code"] = "CART_CHANGED_AFTER_PREVIEW"
            cart = data
        elif kind == "preview":
            if preview is not None:
                trace["error_code"] = "MULTIPLE_PREVIEWS"
            preview = data
        elif kind == "awaiting_consent":
            pending = data
        elif kind == "error":
            trace["error_code"] = data["code"]
        elif kind == "done":
            trace["attempts"] = data["attempts"]
            if "diagnostic" in data:
                trace["diagnostic"] = data["diagnostic"]
            calls = data.get("mcp_calls", calls)
            done = True
    reply = "".join(words)
    trace["turn"] = {
        "message": message,
        "reply": reply,
        "outcome": outcome,
        "preview": preview is not None,
    }
    if not done or "error_code" in trace:
        return "error", calls
    if preview is None or outcome != "incomplete":
        return outcome, calls
    if (
        not cart
        or cart["version"] != preview["version"]
        or cart["items"] != preview["items"]
        or cart["total_paise"] != preview["total_paise"]
        or not pending
        or pending["state"] != "AWAITING_CONSENT"
        or pending["confirmation_id"] != preview["confirmation_id"]
    ):
        return "error", calls
    consent = {"decision": "approve", "confirmation_id": preview["confirmation_id"]}

    async def approve() -> dict:
        result = await client.post(base + "/api/genie/consent", json=consent)
        return result.raise_for_status().json()

    result = await approve()
    if result["state"] == "HIGH_VALUE_AWAITING_AMOUNT":
        if (
            not preview["requires_extra_confirmation"]
            or result["confirmation_id"] != consent["confirmation_id"]
            or result["total_paise"] != preview["total_paise"]
        ):
            return "error", calls
        consent["acknowledge_total_paise"] = preview["total_paise"]
        result = await approve()
    return ("order_possible" if result["state"] == "PLACED" else "error"), calls + 1
