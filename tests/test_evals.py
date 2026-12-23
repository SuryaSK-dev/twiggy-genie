import json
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
