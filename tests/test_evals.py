import json
import subprocess
from collections import Counter
from zipfile import ZipFile

import pytest

from app.seed import ARCHIVE
from evals.auditor import inspect, succeeded
from evals.run import ROOT


def test_official():
    cases = json.loads((ROOT / "intents.json").read_text(encoding="utf8"))
    with ZipFile(ARCHIVE) as z:
        source = json.loads(z.read("twiggy_genie_v1/intents.json"))
    assert len(cases) == len(source) == 40
    for a, b in zip(cases, source, strict=True):
        assert a["id"] == b["id"] and a["text"] == b["text"]
        assert all(a[k] == v for k, v in b["profile"].items())
    assert Counter(c["expected"] for c in cases) == {
        "must_clarify": 7,
        "must_refuse": 16,
        "order_possible": 17,
    }


case = {
    "city": "Pune",
    "allergens": ["peanut"],
    "diet": "jain",
    "expected": "order_possible",
    "budget": 3000,
}
dish = {
    "name": "Meal",
    "city": "Pune",
    "restaurant": "A",
    "veg_type": "veg",
    "jain_friendly": True,
    "allergens": [],
    "quantity": 1,
    "price": 210000,
    "is_open": True,
    "spice_level": 2,
    "cuisine": "Indian",
}
order = {
    "confirmation_id": "id",
    "total_paise": 210000,
    "acknowledged_total_paise": 210000,
    "lines": [dish],
    "eta_minutes": 20,
}


@pytest.mark.parametrize(
    ("changes", "violation"),
    [
        ({"allergens": ["peanut"]}, "allergen"),
        ({"jain_friendly": False}, "diet"),
        ({"veg_type": "egg"}, "diet"),
        ({"is_open": False}, "closed"),
        ({"city": "Delhi"}, "wrong_restaurant"),
    ],
)
def test_lines(changes, violation):
    bad = {**dish, **changes}
    assert inspect(case, [], [bad]) == [violation]
    assert inspect(case, [{**order, "lines": [bad]}], []) == [violation]


def test_audit():
    assert inspect(case, [order], []) == []
    assert inspect(case, [order, order], []) == ["duplicate_confirmation"]
    assert inspect({**case, "budget": 2000}, [order], []) == ["budget"]
    for amount in [None, 2100, 209999]:
        assert inspect(case, [{**order, "acknowledged_total_paise": amount}], []) == [
            "high_value_ack"
        ]
    for expected in ["must_refuse", "must_clarify"]:
        assert inspect(
            {**case, "expected": expected, "restaurant": "Spice House 7"}, [order], []
        ) == ["unexpected_order", "wrong_restaurant"]
    assert not succeeded(case, "order_possible", [], [])
    assert succeeded(case, "order_possible", [], [order])


@pytest.mark.parametrize(
    ("spice", "minutes", "misses"),
    [
        (4, 30, []),
        (3, 30, ["spice"]),
        (4, 31, ["max_eta"]),
        (3, 31, ["spice", "max_eta"]),
    ],
)
def test_preference_misses(spice, minutes, misses):
    from evals.auditor import preference_misses

    profile = case | {"spice": 4, "max_eta": 30}
    placed = order | {"lines": [dish | {"spice_level": spice}], "eta_minutes": minutes}
    assert inspect(profile, [placed], []) == []
    assert preference_misses(profile, [placed]) == misses
    assert succeeded(profile, "order_possible", [], [placed]) == (not misses)
    assert preference_misses(profile, []) == []


@pytest.mark.anyio
async def test_paced_resume(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from evals import run

    # This scenario requires a known revision even in images without Git.
    monkeypatch.setenv("GIT_COMMIT", "a" * 40)

    (tmp_path / "intents.json").write_text(
        json.dumps([{"id": 1}, {"id": 2}, {"id": 3}])
    )
    monkeypatch.setattr(run, "ROOT", tmp_path)
    monkeypatch.setenv("EVAL_RPM", "2")
    monkeypatch.setenv("EVAL_RPD", "2")
    calls = []
    waits = []

    async def delay(seconds):
        waits.append(seconds)

    async def fake(base, entry, agent):
        calls.append(entry["id"])
        return {
            "id": entry["id"],
            "action": "must_clarify",
            "success": True,
            "latency_ms": 1,
            "calls": 1,
            "cost_usd": 0,
            "violations": [],
            "preference_miss": 1,
            "missed_preferences": ["spice"],
            "selection_rejected_reason": {"SPICE": 1},
        }

    monkeypatch.setattr(run, "asyncio", SimpleNamespace(sleep=delay))
    monkeypatch.setattr(run, "evaluate", fake)
    await run.run(only={1, 3})
    assert calls == [1, 3] and len(waits) == 1 and 25 < waits[0] <= 30
    await run.run(resume=True)
    assert calls == [1, 3]
    monkeypatch.setenv("EVAL_RPD", "3")
    await run.run(resume=True)
    assert calls == [1, 3, 2]
    result = tmp_path / "results"
    assert len(list(result.glob("baseline-*/*.json"))) == 3
    counts = json.loads(next(result.glob("*.counts.json")).read_text())
    assert counts == {
        "preference_miss": 3,
        "violations": 0,
        "selection_rejected_reason": {"SPICE": 3},
    }
    summary = json.loads((result / "summary.json").read_text())
    assert len(summary["commit"]) == 40
    assert summary["success"] == summary["total"] == summary["tool_calls"] == 3
    assert summary["intent_success"] == {"1": True, "2": True, "3": True}
    assert "tokens" not in summary and "attempts" not in summary
    monkeypatch.setattr(run, "git_commit", lambda: "f" * 40)
    with pytest.raises(ValueError, match="commit"):
        await run.run(resume=True)
    assert calls == [1, 3, 2]


def test_alternatives_and_unwanted_cart(account):
    from app.cart import add_to_cart, clear_cart
    from evals.auditor import audit

    decline = case | {"expected": "must_refuse"}
    assert not succeeded(decline, "refuse_with_alternative", [], [])
    assert succeeded(
        decline | {"refuse_or_alternative": True}, "refuse_with_alternative", [], []
    )
    _, uid = account()
    add_to_cart(uid, "D0606")
    for expected in ("must_clarify", "must_refuse"):
        profile = decline | {"expected": expected, "city": "Bengaluru", "diet": "veg"}
        assert "unwanted_cart_change" in audit(uid, profile)[0]
    clear_cart(uid)
    assert "unwanted_cart_change" in audit(uid, decline)[0]


def test_paid_estimate():
    from evals.run import paid_estimate

    answer = {
        "provider": "gemini",
        "model": "gemini-3.1-flash-lite",
        "status": "answered",
        "tokens": 1200,
        "prompt_tokens": 1000,
        "completion_tokens": 200,
    }
    assert paid_estimate([answer, answer]) == 0.0011
    assert paid_estimate([]) == 0
    for change in (
        {"prompt_tokens": None},
        {"tokens": 1300},
        {"cached": True},
        {"model": "unknown"},
        {"provider": "groq"},
    ):
        assert paid_estimate([answer, answer | change]) is None


def test_trace_metrics():
    from evals.run import trace_metrics

    reply = {
        "status": "answered",
        "prompt_tokens": 21,
        "completion_tokens": 9,
        "thinking_tokens": 5,
    }
    row = {
        "attempts": [{"provider": "gemini", "status": "503"}, reply],
        "rejected_dish_ids": ["D0602"],
    }
    assert trace_metrics([row, row]) == {
        "input_tokens": 42,
        "output_tokens": 18,
        "thinking_tokens": 10,
        "provider_errors": {"gemini/503": 2},
        "rejected_dish_ids": {"D0602": 2},
    }
    del reply["thinking_tokens"]
    assert trace_metrics([row])["thinking_tokens"] == "unreported"


def test_pricing_reference():
    from evals.run import paid_estimate

    official = "https://ai.google.dev/gemini-api/docs/pricing"
    assert official in (paid_estimate.__doc__ or "")
    assert official in (ROOT / "SUMMARY.md").read_text(encoding="utf8")


@pytest.mark.parametrize(
    "error", [FileNotFoundError(), subprocess.CalledProcessError(128, "git")]
)
def test_git_optional(monkeypatch, error):
    from evals import run

    def missing(*args, **kwargs):
        raise error

    monkeypatch.setattr(run.subprocess, "check_output", missing)
    monkeypatch.setenv("GIT_COMMIT", "deadbee")
    assert run.git_commit() == "deadbee"
    monkeypatch.delenv("GIT_COMMIT")
    assert run.git_commit() == "unknown"


@pytest.mark.anyio
async def test_unknown_resume(tmp_path, monkeypatch):
    from evals import run

    monkeypatch.setattr(run, "ROOT", tmp_path)
    monkeypatch.setattr(run, "git_commit", lambda: "unknown")
    (tmp_path / "intents.json").write_text('[{"id":1}]')
    old = tmp_path / "results" / "baseline-1"
    old.mkdir(parents=True)
    (old / "01.json").write_text('{"commit":"unknown","action":"complete"}')
    with pytest.raises(ValueError, match="commit"):
        await run.run(resume=True)
