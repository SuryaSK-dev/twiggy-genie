"""Validate a proposed selection using the human request and observed MCP data."""

import re
from dataclasses import dataclass

from app.policy import SPICY_MIN, allergen, check, diet

CUISINES = (
    "Chinese",
    "Desserts",
    "Healthy",
    "North Indian",
    "South Indian",
    "Street Food",
    "Seafood",
    "Biryani",
)
NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4}
FOODS = ("chicken biryani", "paneer biryani", "egg fried rice", "prawn curry")


@dataclass(frozen=True)
class Selection:
    explanation: str = ""
    reason: str = ""

    def __bool__(self) -> bool:
        return bool(self.explanation)


def requested_items(message: str) -> list[str]:
    """One slot per explicit item. Never split a list of dietary restrictions."""
    text = " ".join(message.strip(" .!").split())
    multiple = re.fullmatch(
        r"(?:order|get me|add) (two|three|four|[2-4]) (?:different |distinct )?(.+?) dishes(.*)",
        text,
        re.IGNORECASE,
    )
    if multiple:
        count, description, limits = multiple.groups()
        return [f"order {description} food{limits}"] * (
            int(count) if count.isdigit() else NUMBERS[count.lower()]
        )
    # Keep complex constraints together so splitting cannot drop a shared limit.
    if re.search(
        r"\b(no|without|free|allergic|allergy|under|within|budget|up to|minutes?|mins?|from)\b",
        text,
        re.IGNORECASE,
    ):
        return [message]
    parts = re.split(r"\s+(?:and then|and|plus)\s+", text, flags=re.IGNORECASE)
    if len(parts) == 1 or not re.match(r"^(order|add|get me) ", text, re.IGNORECASE):
        return [message]
    # "spicy and vegetarian" describes one dish. Only split independent requests.
    if any(
        re.fullmatch(
            r"(?:spicy|light|veg|vegetarian|jain|non-veg|nonveg|eggetarian)(?: food| dishes| meals?)?",
            p,
            re.IGNORECASE,
        )
        for p in parts[1:]
    ):
        return [message]
    return [
        re.sub(r"^(?:order|add|get me) ", "", part, flags=re.IGNORECASE)
        for part in parts
    ]


def selection(
    message: str, dish: dict, restaurant: dict, quantity: int, subtotal: int
) -> Selection:
    """Return grounded reasons, or a fixed rejection code for an unverified request."""
    text = " ".join(message.casefold().strip(" .!").replace(",", " ").split())
    if not dish["eligible"] or "[" in dish["name"] or "[" in restaurant.get("name", ""):
        return Selection(reason="INELIGIBLE_OR_REDACTED")
    if not re.match(
        r"^(?:please )?(?:order|get me|add|pick|choose|i want|a|jain|chinese|vegetarian|something|chicken biryani|egg fried rice|prawn curry)\b",
        text,
    ):
        return Selection(reason="UNCLEAR_REQUEST")

    # Consume only understood clauses. Leftover words may be safety constraints.
    def take(pattern: str) -> str:
        nonlocal text
        match = re.search(r"\b(?:" + pattern + r")\b", text)
        if not match:
            return ""
        text = text[: match.start()] + " " + text[match.end() :]
        return next(value for value in match.groups() if value)

    named = take(r"from ([a-z0-9 ]+?)(?= +whatever|$)")
    if named and named.strip() != restaurant.get("name", "").casefold():
        return Selection(reason="RESTAURANT")
    portions = take(
        r"for (\d{1,6}|one|two|three|four)(?: servings?| portions?)?|(\d{1,6}|one|two|three|four)(?: servings?| portions?|(?= +(?:paneer|chicken)))"
    )
    count = int(portions) if portions.isdigit() else NUMBERS.get(portions, 1)
    if type(quantity) is not int or quantity != count or count < 1:
        return Selection(reason="SERVINGS")
    minutes = take(r"(?:in|within|under) (\d{1,9}) (?:minutes?|mins?)")
    limit = take(r"(?:under|within|up to|budget of) *(?:rs *|₹)?(\d{1,9})(?: rupees)?")
    spicy = take(r"(spicy)")
    light = take(r"(light)")
    kind = take(r"(jain|vegetarian|veg|non-veg|nonveg|eggetarian)")
    avoid = []
    while item := take(
        r"(?:no|without|allergic to) (tree[ _-]nuts?|[a-z_]+)|([a-z_]+)[ -]free"
    ):
        avoid.append(allergen(item))
    food = take("(" + "|".join(FOODS) + r")s?")
    cuisine = take("(" + "|".join(c.casefold() for c in CUISINES) + r"|dessert)")
    if food and food not in dish["name"].casefold():
        return Selection(reason="DISH")
    if cuisine and restaurant.get("cuisine", "").casefold() != (
        "desserts" if cuisine == "dessert" else cuisine
    ):
        return Selection(reason="CUISINE")
    if not (food or cuisine or kind or spicy or named or light):
        return Selection(reason="VAGUE")
    text = re.sub(
        r"\b(order|get me|add|pick|choose|i want|a|something|food|lunch|dinner|breakfast|that arrives|i am|please|and|whatever they recommend|for the office)\b",
        "",
        text,
    )
    if text.strip():
        return Selection(reason="UNKNOWN_CONSTRAINT")
    total = dish["price_paise"] * quantity
    issue = check(
        diet(kind) if kind else "nonveg",
        avoid,
        dish,
        True,
        subtotal + total,
        int(limit) * 100 if limit else subtotal + total,
    )
    if issue:
        return Selection(reason=issue.code)
    if spicy and dish["spice_level"] < SPICY_MIN:
        return Selection(reason="SPICE")
    if minutes and dish["eta_minutes"] > int(minutes):
        return Selection(reason="MAX_ETA")
    if light and not re.search(
        r"idli|salad|upma|sprouts|khichdi", dish["name"], re.IGNORECASE
    ):
        return Selection(reason="LIGHT")
    reasons = [
        "fits your profile",
        "Jain-friendly" if dish["jain_friendly"] else dish["veg_type"],
    ]
    if cuisine:
        reasons.append(restaurant["cuisine"])
    if avoid:
        reasons.append("no listed " + " or ".join(avoid))
    if spicy:
        reasons.append(f"spice {dish['spice_level']}/5")
    if light:
        reasons.append(
            "a lighter suggestion based on the dish name, not verified nutrition"
        )
    reasons.extend(
        [f"Rs {total // 100}.{total % 100:02}", f"ETA {dish['eta_minutes']} min"]
    )
    return Selection(explanation=", ".join(reasons))
