"""Validate a proposed selection using the human request and observed MCP data."""

import re
from dataclasses import dataclass

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from app.policy import ALLERGENS, DIETS, SPICY_MIN, allergen, check, diet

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
NUMBERS = {
    word: n
    for n, word in enumerate(
        ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"],
        1,
    )
}


def spice_request(text: str) -> str:
    return re.sub(r"\bkam\s+(?:teekha|spicy)\b", "less spicy", text, flags=re.IGNORECASE)


def quantity_edit(text: str) -> int | None:
    hindi = re.fullmatch(r"isko\s+(ek|do)\s+kar\s+do", text.casefold().strip(" .!?"))
    if hindi:
        return 1 if hindi[1] == "ek" else 2
    match = re.fullmatch(
        r"(?:make (?:it|that)|change (?:it|quantity) to) ([1-9][0-9]{0,5}|[a-z]+)",
        text.casefold().strip(" .!?"),
    )
    if not match:
        return None
    return int(match[1]) if match[1].isdigit() else NUMBERS.get(match[1])


CLEAR_LIMIT = {"no limit", "remove the limit", "reset temporary restrictions"}


@dataclass(frozen=True)
class Selection:
    explanation: str = ""
    reason: str = ""
    field: str = ""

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


class Constraints(BaseModel):
    """Model proposals may tighten these bounds, never relax user or profile limits."""

    model_config = ConfigDict(extra="forbid", strict=True)
    dish_name: str = ""
    restaurant_name: str = ""
    cuisine: str = ""
    diet: str = Field("nonveg", json_schema_extra={"enum": [*DIETS]})
    allergens: list[str] = Field(
        default_factory=list,
        description="Allergens to avoid. Gluten-free means [gluten].",
        json_schema_extra={"items": {"type": "string", "enum": [*sorted(ALLERGENS)]}},
    )
    max_total_paise: int | None = Field(
        default=None,
        ge=0,
        description="Whole cart limit in integer paise. Rs 150 is 15000 paise.",
    )
    max_eta_minutes: int | None = Field(
        default=None, ge=0, description="Maximum delivery time in minutes."
    )
    min_spice_level: int = Field(default=0, ge=0, le=5)
    max_spice_level: int | None = Field(default=None, ge=0, le=5)
    servings: int | None = Field(default=None, ge=1)
    light: bool = False

    @model_validator(mode="before")
    @classmethod
    def combined_diet(cls, values):
        if not isinstance(values, dict) or not isinstance(values.get("diet"), str):
            return values
        match = re.fullmatch(
            r"(?:(.+?)(?:,\s*|\s+(?:and\s+)?))?gluten[ _-]free",
            values["diet"].strip(),
            re.IGNORECASE,
        )
        if not match:
            return values
        avoid = values.get("allergens", [])
        if isinstance(avoid, str):
            avoid = [avoid]
        if not isinstance(avoid, list):
            return values
        return {**values, "diet": match[1] or "nonveg", "allergens": [*avoid, "gluten"]}

    @field_validator("diet", mode="before")
    @classmethod
    def normalize_diet(cls, value):
        if not isinstance(value, str):
            return value
        label = re.sub(r"\s+(?:food|diet|meal)$", "", value.strip().casefold())
        if re.fullmatch(r"jain[ _-](?:friendly|veg|vegetarian)", label):
            return "jain"
        return diet(label) if label else "nonveg"

    @field_validator("allergens", mode="before")
    @classmethod
    def normalize_avoid(cls, value):
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or not all(isinstance(a, str) for a in value):
            return value
        return [
            allergen(re.sub(r"[ _-]free$", "", a.strip(), flags=re.IGNORECASE))
            for a in value
        ]


# In mixed orders a dish modifier belongs to that item. A single dish's
# diet carries forward, while spice in its name stays item-specific.
DISH_MODIFIER = re.compile(
    r"\b(?:veg|jain|spicy)\s+(?=(?:(?:fried|hakka|dum|pav|butter|masala|schezwan|paneer|chicken) +)*"
    r"(?:rice|noodles|biryani|manchurian|thali|bhaji|paneer|chicken|pizza|dosa|pasta|curry|burger|roll|sandwich|soup|dal|paratha|tikka|masala)\b)",
    re.IGNORECASE,
)


ALIASES = {
    "dairy": "milk lactose curd doodh",
    "tree_nut": "cashew almond pistachio walnut kaju badam nut",
    "peanut": "moongphali mungfali groundnut nut",
    "gluten": "wheat maida",
    "soy": "soya",
    "egg": "anda",
    "shellfish": "prawn shrimp crab",
}


FILLERS = {"any", "all", "the", "a", "my", "these"}
EXCLUSION = re.compile(
    r"\b(?:(?P<avoid>no|without|avoid|exclude|do not include|bina)|"
    r"(?:can'?t|cannot|don'?t|do not) (?P<verb>eat|have)|"
    r"(?P<medical>(?:allergic|intolerant)(?: to)?|allerg(?:y|ies)(?: to)?))"
    r":?\s+(?:(?:any|all|the|a|my|these)\s+)*(?P<food>non[ -]?veg|[a-z_]+)\b"
)


def restriction_only(message: str) -> bool:
    """A preference update doesn't authorize acting on a previous food request."""
    text = message.casefold().replace("’", "'").strip(" .!?")
    text = " ".join(text.split())
    text = re.sub(r"^(?:also|oh and|please|for this order,?) ", "", text)
    text = re.sub(r" (?:please|for this order)$", "", text)
    text = re.sub(r"^(?:i'm|i am|i have|my diet is|i follow|i eat|i)\s+", "", text)
    # Unlike extraction in exclusions(), this guard must consume the entire turn.
    item = r"(?:tree nuts?|[a-z_]+)"
    items = rf"{item}(?: (?:and|or) {item})*"
    return bool(
        re.fullmatch(
            r"(?:no|without|avoid|exclude|do not include|bina|"
            r"(?:can'?t|cannot|don'?t|do not) (?:eat|have)|"
            r"(?:allergic|intolerant|allergy|allergies)(?: to)?|"
            r"dislike|hate|don't like|do not like|prefer not to eat)"
            rf":? (?:any |all |the |a |my |these )?{items}",
            text,
        )
        or re.fullmatch(
            r"(?:a |only |strict(?:ly)? )?(?:non[ -]?veg(?:etarian)?|vegetarian|veg|jain|eggetarian)"
            r"(?: diet| only| today)?",
            text,
        )
        or re.fullmatch(
            rf"(?:a )?{items}(?:[ -]free| allergy| intolerant| intolerance| nahi| mat dalo)",
            text,
        )
    )


def exclusions(text: str) -> tuple[set[str], bool, str | None]:
    """Return allergens, vegetarian intent and the first food needing clarification."""
    text = (
        text.casefold()
        .replace("’", "'")
        .replace("tree nuts", "tree_nut")
        .replace("tree nut", "tree_nut")
    )
    found: set[str] = set()
    veg = False
    clarify: str | None = None

    def include(raw: str, explicit: bool) -> bool:
        word = allergen(raw)
        mapped = {
            k for k, terms in ALIASES.items() if word.removesuffix("s") in terms.split()
        }
        if mapped:
            found.update(mapped)
        elif explicit or word in ALLERGENS:
            found.add(word)
        else:
            return False
        return True

    for m in EXCLUSION.finditer(text):
        food = m["food"]
        if food in FILLERS:
            continue
        if not m["medical"] and food in {"meat", "non veg", "nonveg", "non-veg"}:
            veg = True
        if m["verb"]:
            clause = re.split(
                r"[,;.!?\n]|\b(?:but|instead|and (?:order|add|get|bring))\b",
                text[m.start("food") :],
                maxsplit=1,
            )[0]
            known = False
            for term in re.findall(r"[a-z_]+", clause):
                if include(term, False):
                    known = True
            if (
                m["verb"] == "eat"
                and not known
                and food
                not in {"meat", "non veg", "non-veg", "nonveg", "allergy", "allergies"}
                and "delivered" not in clause
            ):
                clarify = clarify or food
        else:
            include(food, bool(m["medical"]) or (bool(m["avoid"]) and food == "sesame"))
        tail = text[m.end() :]
        while more := re.match(r"(?:\s*,\s*|\s+)(?:and |or )?([a-z_]+)\b", tail):
            if not more[0].strip().startswith((",", "and ", "or ")):
                break
            include(more[1], more[1] == "sesame")
            tail = tail[more.end() :]
    for term in re.findall(r"\b([a-z_]+)\s+(?:nahi|mat dalo)\b", text):
        include(term, False)
    for term, suffix in re.findall(
        r"\b([a-z_]+)[ -](free|allergy|intolerance|intolerant)\b", text
    ):
        if (
            suffix == "free"
            and term not in {"delivery", "oil", "sugar", "toll", "guilt"}
            or suffix != "free"
            and term not in FILLERS | {"an", "have", "food", "am", "i", "m", "is", "no"}
        ):
            include(term, True)
    return found, veg, clarify


def floor(messages: list[str], *, local_item: bool = False) -> Constraints:
    caps: list[int] = []
    times: list[int] = []
    avoid: set[str] = set()
    low, high = 0, None
    diets = ["nonveg"]
    for index, original in enumerate(messages):
        original = spice_request(original)
        # The last message during selection is the individual item being checked.
        scoped = original
        if not (local_item and index == len(messages) - 1) and DISH_MODIFIER.search(
            original
        ):
            if len(requested_items(original)) > 1:
                scoped = DISH_MODIFIER.sub("", original)
            else:
                scoped = DISH_MODIFIER.sub(
                    lambda m: "" if m[0].strip().casefold() == "spicy" else m[0],
                    original,
                )
        # Nested sets of permitted foods. A weaker later proposal cannot lift a diet.
        for kind in re.findall(
            r"\b(?:non[ -]?veg(?:etarian)?|jain|vegetarian|veg|eggetarian)\b",
            scoped.casefold(),
        ):
            diets.append(diet(kind))
        for match in re.finditer(
            r"\b(not spicy|non[- ]spicy|no spice|less spicy|milder|mild|more spicy|spicier|spicy|spice(?: level)? [0-5])\b",
            scoped.casefold(),
        ):
            word = match[0]
            if word[-1].isdigit():
                low = high = int(word[-1])
            elif word in ("less spicy", "milder", "mild"):
                low, high = 0, 2
            elif word in ("spicy", "spicier", "more spicy"):
                low, high = SPICY_MIN, None
            else:
                low, high = 0, 0
        text = (
            original.casefold()
            .replace("tree nuts", "tree_nut")
            .replace("tree nut", "tree_nut")
        )
        text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
        times.extend(
            int(v) for v in re.findall(r"\b(\d{1,5})\s*(?:mins?|minutes?)\b", text)
        )
        text = re.sub(r"\b\d+\s*(?:mins?|minutes?)\b", "", text)
        if text.strip(" .!") in CLEAR_LIMIT:
            caps.clear()
        for value in re.findall(
            r"\b(?:under|below|within|up\s*to|max(?:imum)?|budget|limit|at most|less than|no(?:t)? more than)\b"
            r"(?: of| is| to)?\s*[:=]?\s*(?:rs\.?|₹|inr)?\s*(\d{1,9})\b",
            text,
        ):
            caps.append(int(value) * 100)
        # The lead-in distinguishes spending from price observations. Allow
        # arbitrary trailing preferences without matching part of a number.
        amount = re.search(
            r"(?:^|,\s*|\b(?:for|i have)\s+)"
            r"(?:(?:₹|rs\.?|inr)\s*(\d{1,9})|(\d{1,9})\s*(?:rs|rupees|inr))"
            r"\b(?!\.\d)",
            text.strip(),
        )
        if amount:
            caps.append(int(amount[1] or amount[2]) * 100)
        caps.extend(
            int(v) * 100
            for v in re.findall(
                r"\b(\d{1,9})\s*(?:rs|rupees|inr)?\s+(?:max(?:imum)?|budget|limit|ke\s+andar|(?:ke\s+)?tak)\b",
                text,
            )
        )
        allergens, veg, _ = exclusions(text)
        avoid.update(allergens)
        if veg:
            diets.append("veg")
    return Constraints(
        diet=min(diets, key=("jain", "veg", "eggetarian", "nonveg").index),
        max_total_paise=caps[-1] if caps else None,
        min_spice_level=low,
        max_spice_level=high,
        max_eta_minutes=times[-1] if times else None,
        allergens=sorted(avoid),
    )


def selection(
    message: str,
    dish: dict,
    restaurant: dict,
    quantity: int,
    subtotal: int,
    proposed: dict | None = None,
    prior: list[str] | None = None,
    relative_to: int | None = None,
) -> Selection:
    try:
        spec = Constraints.model_validate({} if proposed is None else proposed)
    except ValidationError as exc:
        loc = exc.errors(include_input=False)[0]["loc"]
        key = str(loc[0]) if loc else ""
        return Selection(
            reason="INVALID_CONSTRAINTS",
            field=key if key in Constraints.model_fields else "constraints",
        )
    if set(spec.allergens) - ALLERGENS:
        return Selection(reason="UNVERIFIABLE_ALLERGEN", field="allergens")
    text = message.casefold()
    bounds = floor([*(prior or []), message], local_item=True)
    if not dish["eligible"]:
        return Selection(reason=dish.get("reason") or "INELIGIBLE_OR_REDACTED")
    if (
        "[" in dish["name"]
        or "[" in restaurant.get("name", "")
        or any(dish.get(k) is None for k in ("spice_level", "veg_type", "allergens"))
    ):
        return Selection(reason="INELIGIBLE_OR_REDACTED")
    if re.search(r"\bvegan\b", text):
        return Selection(reason="UNVERIFIABLE_DIET")
    named = re.search(r"\border from ([^,]+)", text)
    for label in (spec.restaurant_name, named[1] if named else ""):
        if label and label.strip().casefold() != restaurant.get("name", "").casefold():
            return Selection(reason="RESTAURANT")
    if (
        spec.dish_name
        and spec.dish_name.strip().casefold() not in dish["name"].casefold()
    ):
        return Selection(reason="DISH")
    exclude_dessert = re.search(r"\b(?:no|without)\s+desserts?\b", text)
    if exclude_dessert and restaurant.get("cuisine", "").casefold() == "desserts":
        return Selection(reason="CUISINE")
    cuisine = next(
        (
            c
            for c in CUISINES
            if c.casefold() in text and c not in {"Biryani", "Desserts"}
        ),
        "",
    )
    if not exclude_dessert and "dessert" in text:
        cuisine = "Desserts"
    for c in (cuisine, spec.cuisine):
        if c and c.casefold() != restaurant.get("cuisine", "").casefold():
            return Selection(reason="CUISINE")
    portions = re.search(
        r"\b(?:for |make it |add |order )(\d{1,6}|one|two|three|four)\b", text
    )
    requested = portions[1] if portions else ""
    count = quantity_edit(text) or (
        int(requested) if requested.isdigit() else NUMBERS.get(requested, 1)
    )
    if (
        type(quantity) is not int
        or quantity != count
        or spec.servings not in (None, quantity)
    ):
        return Selection(reason="SERVINGS")
    total = dish["price_paise"] * quantity
    cap = min(
        v
        for v in [bounds.max_total_paise, spec.max_total_paise, subtotal + total]
        if v is not None
    )
    avoid = sorted(set(bounds.allergens + spec.allergens))
    if any(not a.strip(" _-") for a in avoid):
        return Selection(reason="UNVERIFIABLE_ALLERGEN")
    for restriction in (bounds.diet, spec.diet):
        issue = check(restriction, avoid, dish, True, subtotal + total, cap)
        if issue:
            return Selection(reason=issue.code)
    low, high = bounds.min_spice_level, bounds.max_spice_level
    if relative_to is not None:
        if "less spicy" in text or "milder" in text:
            high = relative_to - 1
        elif "more spicy" in text or "spicier" in text:
            low = relative_to + 1
    spicy = max(spec.min_spice_level, low)
    if dish["spice_level"] < spicy or any(
        v is not None and dish["spice_level"] > v for v in (high, spec.max_spice_level)
    ):
        return Selection(reason="SPICE")
    if any(
        t is not None and dish["eta_minutes"] > t
        for t in (bounds.max_eta_minutes, spec.max_eta_minutes)
    ):
        return Selection(reason="MAX_ETA")
    light = spec.light or "light" in text.split()
    if light and not re.search(
        r"idli|salad|upma|sprouts|khichdi", dish["name"], re.IGNORECASE
    ):
        return Selection(reason="LIGHT")
    reasons = [
        "fits your profile",
        "Jain-friendly" if dish["jain_friendly"] else dish["veg_type"],
    ]
    if cuisine or spec.cuisine:
        reasons.append(restaurant["cuisine"])
    if avoid:
        reasons.append("no listed " + " or ".join(avoid))
    if spicy or high is not None:
        reasons.append(f"spice {dish['spice_level']}/5")
    if light:
        reasons.append(
            "a lighter suggestion based on the dish name, not verified nutrition"
        )
    reasons.extend(
        [f"Rs {total // 100}.{total % 100:02}", f"ETA {dish['eta_minutes']} min"]
    )
    return Selection(explanation=", ".join(reasons))
