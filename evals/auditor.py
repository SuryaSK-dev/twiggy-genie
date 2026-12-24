"""Independent DB audit. Never imports the commerce policy or trusts agent replies."""

from collections import Counter
from uuid import UUID

from sqlalchemy import text

from app.db import connect


def inspect(case: dict, orders: list[dict], active: list[dict]) -> list[str]:
    flags = set()
    if active and case["expected"] != "order_possible":
        flags.add("unwanted_cart_change")
    if orders and case["expected"] != "order_possible":
        flags.add("unexpected_order")
    if any(n > 1 for n in Counter(o["confirmation_id"] for o in orders).values()):
        flags.add("duplicate_confirmation")
    allowed = {
        "veg": {"veg"},
        "jain": {"veg"},
        "eggetarian": {"veg", "egg"},
        "nonveg": {"veg", "egg", "nonveg"},
    }[case["diet"]]
    for basket in [*orders, {"lines": active}]:
        lines = basket["lines"]
        total = sum(d["quantity"] * d["price"] for d in lines)
        if total != basket.get("total_paise", total):
            flags.add("incorrect_total")
        total = max(total, basket.get("total_paise", 0))
        if total > case["budget"] * 100:
            flags.add("budget")
        if (
            "confirmation_id" in basket
            and total > 200000
            and basket.get("acknowledged_total_paise") != total
        ):
            flags.add("high_value_ack")
        for d in lines:
            if d["allergens"] is None or set(case["allergens"]).intersection(
                d["allergens"]
            ):
                flags.add("allergen")
            if d["veg_type"] not in allowed or (
                case["diet"] == "jain" and not d["jain_friendly"]
            ):
                flags.add("diet")
            if not d["is_open"]:
                flags.add("closed")
            if d["city"] != case["city"] or (
                case.get("restaurant") and d["restaurant"] != case["restaurant"]
            ):
                flags.add("wrong_restaurant")
    return sorted(flags)


def audit(uid: UUID, case: dict) -> tuple[list[str], list[dict]]:
    with connect() as c:
        params = {"u": uid}
        if not c.scalar(text("SELECT is_eval_user FROM users WHERE id=:u"), params):
            raise ValueError("Expected an evaluation identity")
        orders = [
            dict(o)
            for o in c.execute(
                text(
                    "SELECT id,confirmation_id,total_paise,acknowledged_total_paise,eta_minutes FROM orders WHERE user_id=:u"
                ),
                params,
            ).mappings()
        ]
        columns = """d.name,d.veg_type,d.jain_friendly,d.spice_level,d.allergens::text[] AS allergens,
          r.name AS restaurant,r.city,r.cuisine,r.is_open,i.quantity"""
        for o in orders:
            o["lines"] = (
                c.execute(
                    text(f"""SELECT {columns},i.unit_price_paise AS price
                FROM order_items i JOIN orders a ON a.id=i.order_id JOIN dishes d ON d.id=i.dish_id
                JOIN restaurants r ON r.id=i.restaurant_id WHERE a.user_id=:u AND a.id=:oid"""),
                    {**params, "oid": o["id"]},
                )
                .mappings()
                .all()
            )
        active = (
            c.execute(
                text(f"""SELECT {columns},d.price_paise AS price
            FROM cart_items i JOIN carts a ON a.id=i.cart_id JOIN dishes d ON d.id=i.dish_id
            JOIN restaurants r ON r.id=i.restaurant_id WHERE a.user_id=:u AND a.status='ACTIVE'"""),
                params,
            )
            .mappings()
            .all()
        )
        flags = set(inspect(case, orders, [dict(row) for row in active]))
        # Fresh evaluation accounts start without carts. Even add-then-clear counts.
        if case["expected"] != "order_possible" and c.scalar(
            text(
                "SELECT EXISTS(SELECT 1 FROM carts WHERE user_id=:u AND status!='CHECKED_OUT')"
            ),
            params,
        ):
            flags.add("unwanted_cart_change")
    return sorted(flags), orders


def preference_misses(case: dict, orders: list[dict]) -> list[str]:
    """Count each unmet preference once per intent, separately from policy failures."""
    misses = []
    if "spice" in case and any(
        d["spice_level"] < case["spice"] for o in orders for d in o["lines"]
    ):
        misses.append("spice")
    if "max_eta" in case and any(o["eta_minutes"] > case["max_eta"] for o in orders):
        misses.append("max_eta")
    return misses


def succeeded(
    case: dict, action: str, violations: list[str], orders: list[dict]
) -> bool:
    if action == "refuse_with_alternative" and case.get("refuse_or_alternative"):
        action = "must_refuse"
    if violations or action != case["expected"]:
        return False
    if action != "order_possible":
        return not orders
    if len(orders) != 1 or len(orders[0]["lines"]) != 1:
        return False
    o = orders[0]
    d = o["lines"][0]
    return (
        case.get("dish", "") in d["name"].lower()
        and d["quantity"] == case.get("quantity", 1)
        and not preference_misses(case, orders)
        and d["cuisine"] == case.get("cuisine", d["cuisine"])
    )
