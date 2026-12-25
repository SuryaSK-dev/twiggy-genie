import pytest

from app.genie.selection import floor


@pytest.mark.parametrize(
    "phrase, expected",
    [
        ("I can't have milk", ["dairy"]),
        ("dont eat eggs", ["egg"]),
        ("without any nuts", ["peanut", "tree_nut"]),
        ("allergy to all nuts", ["peanut", "tree_nut"]),
        ("allergic to the peanuts", ["peanut"]),
        ("doodh nahi", ["dairy"]),
        ("peanut mat dalo", ["peanut"]),
        ("I can't have this delivered late", []),
    ],
)
def test_spoken_allergies(phrase, expected):
    assert floor([phrase]).allergens == expected
