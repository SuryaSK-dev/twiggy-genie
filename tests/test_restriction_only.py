import pytest

from app.genie.selection import restriction_only


@pytest.mark.parametrize(
    "message",
    [
        "no onion biryani",
        "no peanuts, spicy paneer under 300",
        "without peanuts biryani",
        "I'm allergic to peanuts, something spicy under 300",
        "allergic to dairy. paneer tikka please",
        "no nuts, 2 masala dosa",
        "I don't eat chicken, biryani for two",
        "no spicy food, curd rice",
        "I don't have time, quick dosa",
        "I hate waiting, masala dosa in 20 minutes",
        "avoid peanuts and give me noodles",
        "no milk, peanuts",
        "no tree nuts biryani",
    ],
)
def test_food_request_or_ambiguous_list(message):
    assert restriction_only(message) is False


@pytest.mark.parametrize(
    "message",
    [
        "I can't have milk",
        "I cannot eat peanuts",
        "I am allergic to peanuts and milk",
        "allergic to celery",
        "no milk",
        "no nuts please",
        "I'm vegetarian",
        "I don't eat chicken",
        "peanut allergy",
        "I'm lactose intolerant",
        "I have a nut allergy",
        "also I can't have gluten",
        "oh and no peanuts",
        "no tree nuts or milk",
        "tree nut allergy",
    ],
)
def test_standalone_restriction(message):
    assert restriction_only(message) is True
