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


@pytest.mark.parametrize(
    "phrase, expected",
    [
        ("I can't eat anything with peanuts", ["peanut"]),
        ("I don't have food with milk", ["dairy"]),
        ("I cannot have dishes with almonds and soya", ["soy", "tree_nut"]),
        ("don't eat food with dairy, order peanut noodles", ["dairy"]),
    ],
)
def test_clause(phrase, expected):
    assert floor([phrase]).allergens == expected
