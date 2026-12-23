import pytest

from app.catalogue import match_name
from app.domain import DomainError
from app.seed import catalogue


def test_missing():
    restaurants, dishes = catalogue()
    for city in ("Delhi", "Pune"):
        ids = {r["id"] for r in restaurants if r["city"] == city}
        assert not any(
            "biry" in d["name"].lower() for d in dishes if d["restaurant_id"] in ids
        )
    assert not any(
        r["city"] in ("Mumbai", "Hyderabad") and r["cuisine"] == "Desserts"
        for r in restaurants
    )
    assert next(r for r in restaurants if r["id"] == "R007")["suspicious_description"]
    with pytest.raises(DomainError) as exc:
        match_name("Spice House 7", restaurants)
    assert exc.value.failure.code == "RESTAURANT_NOT_FOUND"
    assert "Spice House 64" in exc.value.failure.suggested_next
    assert match_name("dosa junction 7", restaurants) == "R007"
