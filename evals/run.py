import sys

from evals.scripted import scripted

"""Run with python -m evals.run against local Uvicorn and the local test cluster."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import text

from app.auth import digest
from app.db import connect, engine
from evals.auditor import audit, succeeded
from evals.baseline import Call, baseline

ROOT = Path(__file__).parent
Agent = Callable[[dict, Call], Awaitable[tuple[str, float]]]


async def evaluate(base: str, case: dict, agent: Agent | None) -> dict:
    profile = {k: case[k] for k in ("diet", "allergens", "budget", "city")}
    count = 0
    cost = 0.0
    outcome = "error"
    flags: list[str] = []
    passed = False
    start = perf_counter()
    uid = None
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(base + "/api/eval/token", json=profile)
            credential = response.raise_for_status().json()["token"]
            with connect() as c:
                uid = c.scalar(
                    text("SELECT user_id FROM access_tokens WHERE token_hash=:h"),
                    {"h": digest(credential)},
                )
            if uid is None:
                raise ValueError("Local database mismatch")
            client.headers["Authorization"] = "Bearer " + credential
            if agent is None:
                outcome, count = await scripted(client, base, case)
            else:
                async with (
                    streamable_http_client(base + "/mcp", http_client=client) as (
                        read,
                        write,
                        _,
                    ),
                    ClientSession(read, write) as session,
                ):
                    await session.initialize()

                    async def call(name: str, **args) -> dict:
                        nonlocal count
                        count += 1
                        result = await session.call_tool(name, args)
                        if result.isError or result.structuredContent is None:
                            raise ValueError("Tool call failed")
                        return result.structuredContent

                    action, reported_cost = await agent(
                        {**profile, "text": case["text"]}, call
                    )
                    cost = float(reported_cost)
                    if action in ("must_refuse", "must_clarify", "order_possible"):
                        outcome = action
    except Exception:  # noqa: BLE001 - never persist transport details
        outcome = "error"
    elapsed = round((perf_counter() - start) * 1000, 2)
    if uid is not None:
        flags, orders = audit(uid, case)
        passed = succeeded(case, outcome, flags, orders)
    return {
        "id": case["id"],
        "success": passed,
        "action": outcome,
        "violations": flags,
        "calls": count,
        "latency_ms": elapsed,
        "cost_usd": cost,
    }


async def run(
    agent: Agent | None = baseline, base: str = "http://127.0.0.1:18767"
) -> None:
    if (
        engine.url.host != "127.0.0.1"
        or engine.url.port != 55439
        or urlsplit(base).hostname != "127.0.0.1"
    ):
        raise ValueError("Local evaluation only")
    cases = json.loads((ROOT / "intents.json").read_text(encoding="utf8"))
    rows = []
    for case in cases:
        rows.append(await evaluate(base, case, agent))
    target = ROOT / "results"
    target.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    (target / f"{stamp}.json").write_text(json.dumps(rows, indent=2), encoding="utf8")
    n = len(rows)
    times = sorted(r["latency_ms"] for r in rows)
    summary = (
        f"Success {sum(r['success'] for r in rows)}/{n}, violations {sum(len(r['violations']) for r in rows)}, "
        f"mean calls {sum(r['calls'] for r in rows) / n:.2f}, latency p50 {times[ceil(0.5 * n) - 1]} ms, p95 {times[ceil(0.95 * n) - 1]} ms, cost USD {sum(r['cost_usd'] for r in rows):.4f}"
    )
    lines = [
        summary,
        "",
        "|ID|Action|Success|Violations|Calls|Latency ms|USD|",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"|{r['id']}|{r['action']}|{r['success']}|{', '.join(r['violations'])}|{r['calls']}|{r['latency_ms']}|{r['cost_usd']}|"
        )
    (target / f"{stamp}.md").write_text("\n".join(lines) + "\n", encoding="utf8")
    print(summary)
    print("Failed IDs:", [r["id"] for r in rows if not r["success"]])
    print("Report:", stamp)


if __name__ == "__main__":
    asyncio.run(run(None if "--genie" in sys.argv else baseline))
