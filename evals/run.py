"""Run with python -m evals.run against local Uvicorn and the local test cluster."""

import argparse
import asyncio
import json
import os
import subprocess
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from time import perf_counter
from typing import Literal
from urllib.parse import urlsplit
from zipfile import ZipFile

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import text

from app.auth import digest
from app.db import connect, engine
from app.seed import ARCHIVE
from evals.auditor import audit, preference_misses, succeeded
from evals.baseline import Call, baseline
from evals.real import real_turn
from evals.scripted import scripted

ROOT = Path(__file__).parent
Agent = Callable[[dict, Call], Awaitable[tuple[str, float]]]


def paid_estimate(attempts: list[dict]) -> float | None:
    """Standard uncached text tariff, https://ai.google.dev/gemini-api/docs/pricing#gemini-3.1-flash-lite"""
    usd_per_million = 0.0
    for a in attempts:
        if a.get("status") != "answered":
            continue
        prompt, output = a.get("prompt_tokens"), a.get("completion_tokens")
        if (
            a.get("provider") != "gemini"
            or a.get("model") != "gemini-3.1-flash-lite"
            or a.get("cached")
            or type(prompt) is not int
            or type(output) is not int
            or min(prompt, output) < 0
            or prompt + output != a.get("tokens")
        ):
            return None
        usd_per_million += 0.25 * prompt + 1.50 * output
    return usd_per_million / 1_000_000


def trace_metrics(rows: list[dict]) -> dict:
    attempts = [a for row in rows for a in row.get("attempts", [])]
    answered = [a for a in attempts if a["status"] == "answered"]

    def measured(field):
        if not answered or any(type(a.get(field)) is not int for a in answered):
            return "unreported"
        return sum(a[field] for a in answered)

    return {
        "input_tokens": measured("prompt_tokens"),
        "output_tokens": measured("completion_tokens"),
        "thinking_tokens": measured("thinking_tokens"),
        "provider_errors": dict(
            Counter(
                f"{a['provider']}/{a['status']}"
                for a in attempts
                if a["status"] != "answered"
            )
        ),
        "rejected_dish_ids": dict(
            Counter(d for r in rows for d in r.get("rejected_dish_ids", []))
        ),
    }


async def evaluate(
    base: str, case: dict, agent: Agent | Literal["real"] | None
) -> dict:
    profile = {k: case[k] for k in ("diet", "allergens", "budget", "city")}
    trace: dict = {}
    count = 0
    cost: float | None = None if agent == "real" else 0.0
    outcome = "error"
    flags: list[str] = []
    rejected: Counter[str] = Counter()
    misses: list[str] = []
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
            if agent == "real":
                outcome, count = await real_turn(
                    client, base, case["text"], rejected, trace
                )
            elif agent is None:
                outcome, count = await scripted(client, base, case, rejected)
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
        misses = preference_misses(case, orders)
        passed = succeeded(case, outcome, flags, orders)
    attempts = trace.get("attempts", [])
    answered = [a for a in attempts if a["status"] == "answered"]
    tokens = (
        sum(a.get("tokens", 0) for a in answered)
        if all("tokens" in a for a in answered)
        else None
    )
    return {
        **trace,
        "expected": case["expected"],
        "mcp_calls": count,
        "provider_requests": len(attempts),
        "tokens": tokens,
        "fallbacks": sum(
            a["provider"] == "groq"
            and any(
                b["provider"] == "gemini" and b["round"] == a["round"] for b in attempts
            )
            for a in answered
        ),
        "id": case["id"],
        "success": passed,
        "action": outcome,
        "violations": flags,
        "preference_miss": len(misses),
        "missed_preferences": misses,
        "selection_rejected_reason": dict(rejected),
        "calls": count,
        "latency_ms": elapsed,
        "cost_usd": cost,
        "paid_estimate_usd": paid_estimate(attempts),
        "free_tier_spend_inr": 0,
    }


def save(path: Path, data: object) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf8")
    tmp.replace(path)


async def reserve(path: Path, rpm: int, rpd: int) -> bool:
    """Single local runner. Persist reservations before starting each intent."""
    ledger = json.loads(path.read_text()) if path.exists() else {}
    now = datetime.now(UTC)
    if (
        rpd
        and ledger.get("day") == now.date().isoformat()
        and ledger.get("count", 0) >= rpd
    ):
        return False
    delay = ledger.get("last", 0) + 60 / rpm - now.timestamp() if rpm else 0
    if delay > 0:
        await asyncio.sleep(delay)
        now = datetime.now(UTC)
    day = now.date().isoformat()
    count = ledger.get("count", 0) if ledger.get("day") == day else 0
    save(path, {"day": day, "count": count + 1, "last": now.timestamp()})
    return True


def git_commit() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except (FileNotFoundError, subprocess.CalledProcessError):
        return os.getenv("GIT_COMMIT", "").strip() or "unknown"


async def run(
    agent: Agent | Literal["real"] | None = baseline,
    base: str = "http://127.0.0.1:18767",
    *,
    resume: bool = False,
    only: set[int] | None = None,
) -> None:
    if (
        engine.url.host != "127.0.0.1"
        or engine.url.port != 55439
        or urlsplit(base).hostname != "127.0.0.1"
    ):
        raise ValueError("Local evaluation only")
    cases = json.loads((ROOT / "intents.json").read_text(encoding="utf8"))
    if agent == "real":
        with ZipFile(ARCHIVE) as archive:
            official = json.loads(archive.read("twiggy_genie_v1/intents.json"))
        allowed = {
            row["id"] for row in official if row["expect"].get("refuse_or_alternative")
        }
        for case in cases:
            case["refuse_or_alternative"] = case["id"] in allowed
    if only is not None:
        if not only or only - {c["id"] for c in cases}:
            raise ValueError("Unknown intent ID")
        cases = [c for c in cases if c["id"] in only]
    rpm, rpd = (int(os.getenv(k, "0")) for k in ("EVAL_RPM", "EVAL_RPD"))
    if min(rpm, rpd) < 0:
        raise ValueError("Expected non-negative limits")
    target = ROOT / "results"
    target.mkdir(exist_ok=True)
    mode = "real" if agent == "real" else "genie" if agent is None else "baseline"
    previous = sorted(p for p in target.glob(mode + "-*") if p.is_dir())
    if resume and not previous:
        raise ValueError("No previous run for this mode")
    folder = (
        previous[-1]
        if resume
        else target / (mode + "-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ"))
    )
    commit = git_commit()
    saved = [json.loads(p.read_text()) for p in folder.glob("*.json")] if resume else []
    if resume and (
        commit == "unknown"
        or not saved
        or any(row.get("commit") != commit for row in saved)
    ):
        raise ValueError(
            "Missing or different git commit. Start a fresh run without --resume."
        )
    if mode == "real" and any("mcp_calls" not in row for row in saved):
        raise ValueError(
            "Start a new real run before resuming: older results lack structured outcomes and MCP counts."
        )
    stamp = folder.name
    for case in cases:
        path = folder / f"{case['id']:02}.json"
        if (
            resume
            and path.exists()
            and json.loads(path.read_text())["action"] != "error"
        ):
            continue
        if not await reserve(target / f"{mode}.quota.json", rpm, rpd):
            print("Daily limit reached. Resume on the next UTC day.")
            break
        folder.mkdir(exist_ok=True)
        result = await evaluate(base, case, agent)
        save(path, {**result, "commit": commit})
        if mode == "real" and result.get("error_code") in {
            "PROVIDER_NOT_CONFIGURED",
            "RATE_LIMIT",
            "WRONG_MODE",
        }:
            print(
                result["error_code"],
                "Paused. Resume after fixing server settings or quota.",
            )
            break
    rows = [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]
    if not rows:
        print("No completed intents.")
        return
    save(target / f"{stamp}.json", rows)
    rejected: Counter[str] = Counter()
    for row in rows:
        rejected.update(row["selection_rejected_reason"])
    misses = sum(r["preference_miss"] for r in rows)
    save(
        target / f"{stamp}.counts.json",
        {
            "selection_rejected_reason": dict(rejected),
            "preference_miss": misses,
            "violations": sum(len(r["violations"]) for r in rows),
        },
    )
    groups = {}
    for label in ("order_possible", "must_refuse", "must_clarify"):
        group = [r for r in rows if r.get("expected") == label]
        groups[label] = {
            "success": sum(r["success"] for r in group),
            "total": len(group),
        }

    def total(field):
        return (
            sum(r[field] for r in rows)
            if all(r.get(field) is not None for r in rows)
            else None
        )

    metrics = {
        k: total(k)
        for k in ("mcp_calls", "provider_requests", "tokens", "fallbacks", "cost_usd")
    }
    metrics.update(trace_metrics(rows))
    estimate = total("paid_estimate_usd")
    metrics["paid_estimate_usd"] = round(estimate, 8) if estimate is not None else None
    metrics["free_tier_spend_inr"] = 0
    if mode == "real":
        metrics["cost_usd"] = None
    save(
        target / f"{stamp}.metrics.json",
        {
            "commit": commit,
            "by_class": groups,
            "violations": sum(len(r["violations"]) for r in rows),
            "preference_miss": misses,
            **metrics,
        },
    )
    n = len(rows)
    times = sorted(r["latency_ms"] for r in rows)
    models = sorted(
        {
            a["model"]
            for row in rows
            for a in row.get("attempts", [])
            if a.get("model") and a.get("status") == "answered"
        }
    )
    save(
        target / "summary.json",
        {
            "commit": commit,
            "date": datetime.now(UTC).isoformat(),
            "run": stamp,
            "mode": mode,
            "model": models
            if mode == "real"
            else ["FakeLLM"]
            if mode == "genie"
            else [],
            "intent_success": {str(r["id"]): r["success"] for r in rows},
            "success": sum(r["success"] for r in rows),
            "total": n,
            "by_class": groups,
            "violations": sum(len(r["violations"]) for r in rows),
            "preference_miss": misses,
            "tool_calls": sum(r["calls"] for r in rows),
            "mean_tool_calls": sum(r["calls"] for r in rows) / n,
            "latency_ms": {
                "p50": times[ceil(0.5 * n) - 1],
                "p95": times[ceil(0.95 * n) - 1],
            },
            "provider_requests": metrics["provider_requests"],
            "fallbacks": metrics["fallbacks"],
            "cost_usd": metrics["cost_usd"],
            "paid_estimate_usd": metrics["paid_estimate_usd"],
            "free_tier_spend_inr": metrics["free_tier_spend_inr"],
        },
    )
    summary = (
        f"Success {sum(r['success'] for r in rows)}/{n}, violations {sum(len(r['violations']) for r in rows)}, "
        f"preference_miss {misses}, selection_rejected_reason {dict(rejected)}, "
        f"mean MCP calls {sum(r['calls'] for r in rows) / n:.2f}, latency p50 {times[ceil(0.5 * n) - 1]} ms, p95 {times[ceil(0.95 * n) - 1]} ms"
        + "\n"
        + ", ".join(
            f"{label} {g['success']}/{g['total']}" for label, g in groups.items()
        )
        + "\n"
        + ", ".join(
            f"{k} {v if v is not None else 'unmeasured'}" for k, v in metrics.items()
        )
    )
    lines = [
        f"Git commit: {commit}",
        summary,
        "",
        "Spent Rs 0 under the free-tier setup (no billing lookup). Paid estimates use standard text pricing only.",
        "",
        "|ID|Action|Success|Violations|Preference misses|Rejections|MCP|Provider requests|Tokens|Fallbacks|Latency ms|USD|Paid estimate USD|",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        price = r.get("paid_estimate_usd")
        lines.append(
            f"|{r['id']}|{r['action']}|{r['success']}|{', '.join(r['violations'])}|{', '.join(r['missed_preferences'])}|{r['selection_rejected_reason']}|{r['calls']}|{r.get('provider_requests', '-')}|{r.get('tokens') if r.get('tokens') is not None else 'unmeasured'}|{r.get('fallbacks', '-')}|{r['latency_ms']}|{r['cost_usd'] if mode != 'real' and r['cost_usd'] is not None else 'unmeasured'}|{price if price is not None else 'unmeasured'}|"
        )
    (target / f"{stamp}.md").write_text("\n".join(lines) + "\n", encoding="utf8")
    print(summary)
    print("Failed IDs:", [r["id"] for r in rows if not r["success"]])
    print("Report:", stamp)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Local intent pacing via EVAL_RPM and EVAL_RPD (UTC, 0 disables each limit)."
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--genie", action="store_true")
    modes.add_argument(
        "--real",
        action="store_true",
        help="Send one original intent to a local free-provider Genie server",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Continue latest run in this mode. Retry transport errors.",
    )
    parser.add_argument(
        "--only", nargs="+", help="Intent IDs separated by commas or spaces"
    )
    args = parser.parse_args()
    ids = (
        {int(i) for group in args.only for i in group.split(",")} if args.only else None
    )
    asyncio.run(
        run(
            "real" if args.real else None if args.genie else baseline,
            resume=args.resume,
            only=ids,
        )
    )
