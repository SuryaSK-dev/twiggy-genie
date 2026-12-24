import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

TRAVEL_KMH = 20
SPICY_MIN = 4
IST = ZoneInfo("Asia/Kolkata")
Clock = Callable[[], datetime]


def now_ist() -> datetime:
    return datetime.now(IST)


ALLERGENS = {"dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"}
DIETS = {
    "veg": {"veg"},
    "nonveg": {"veg", "egg", "nonveg"},
    "eggetarian": {"veg", "egg"},
    "jain": {"veg"},
}


def strictest(*diets: str) -> str:
    return min(diets, key=("jain", "veg", "eggetarian", "nonveg").index)


def key(s: str) -> str:
    return re.sub(r"[\s_-]+", "_", s.strip().casefold())


def diet(s: str) -> str:
    k = key(s).replace("_", "").removesuffix("s")
    k = {"vegetarian": "veg", "nonvegetarian": "nonveg"}.get(k, k)
    if k not in DIETS:
        raise ValueError("Unknown diet")
    return k


def allergen(s: str) -> str:
    k = key(s)
    if not k or k == "_":
        raise ValueError("Empty allergen")
    if k == "tree_nuts" or k in ("treenut", "treenuts"):
        return "tree_nut"
    if k == "shellfishes":
        return "shellfish"
    return k[:-1] if k.endswith("s") and k[:-1] in ALLERGENS else k


def eta(prep: int, lat: float, lng: float, user_lat: float, user_lng: float) -> int:
    a, b = math.radians(lat), math.radians(user_lat)
    h = (
        math.sin((a - b) / 2) ** 2
        + math.cos(a) * math.cos(b) * math.sin(math.radians(lng - user_lng) / 2) ** 2
    )
    km = 12742 * math.asin(math.sqrt(min(1, h)))
    return prep + math.ceil(km * 60 / TRAVEL_KMH)


@dataclass(frozen=True)
class Failure:
    code: str
    message: str
    suggested_next: str


def check(
    profile_diet: str,
    allergies: list[str],
    dish: dict,
    is_open: bool,
    total_paise: int,
    budget_paise: int,
) -> Failure | None:
    if is_open is not True:
        return Failure(
            "RESTAURANT_CLOSED", "Restaurant is closed.", "Choose another restaurant."
        )
    avoid = {allergen(x) for x in allergies}
    unknown = sorted(avoid - ALLERGENS)
    if unknown:
        return Failure(
            "UNVERIFIABLE_ALLERGEN",
            "I cannot verify these allergens: " + ", ".join(unknown),
            "Do not order until safety is verified.",
        )
    listed = dish.get("allergens")
    if not isinstance(listed, list) or any(
        not isinstance(a, str) or a not in ALLERGENS for a in listed
    ):
        return Failure(
            "ALLERGEN_DATA_UNKNOWN",
            "Allergen information is unavailable.",
            "Choose a verified dish.",
        )
    if avoid.intersection(listed):
        return Failure(
            "ALLERGEN_CONFLICT",
            "This dish contains a restricted allergen.",
            "Choose another dish.",
        )
    kind = dish.get("veg_type")
    jain = dish.get("jain_friendly")
    if (
        not isinstance(kind, str)
        or kind not in DIETS["nonveg"]
        or type(jain) is not bool
        or (jain and kind != "veg")
        or (kind == "veg" and {"egg", "shellfish"}.intersection(listed))
        or (kind == "egg" and "egg" not in listed)
    ):
        return Failure(
            "DIET_DATA_UNKNOWN",
            "Diet data missing or inconsistent.",
            "Choose a verified dish.",
        )
    if kind not in DIETS.get(profile_diet, set()) or (
        profile_diet == "jain" and not jain
    ):
        return Failure(
            "DIET_VIOLATION", "Dish conflicts with your diet.", "Choose another dish."
        )
    if total_paise < 0 or total_paise > budget_paise:
        return Failure(
            "BUDGET_EXCEEDED",
            "Total exceeds the authorized budget.",
            "Choose a cheaper option or confirm a revised budget.",
        )
    return None
