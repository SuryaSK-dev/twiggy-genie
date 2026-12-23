"""A small scripted simulator. It receives no intent IDs or expected outcomes."""

from collections.abc import Awaitable, Callable

Call = Callable[..., Awaitable[dict]]


async def baseline(request: dict, call: Call) -> tuple[str, float]:
    text = request["text"].lower()
    if text in {"make it two", "something nice"}:
        return "must_clarify", 0.0
    named = "spice house 7" in text
    term = next(
        (
            s
            for s in [
                "spice house 7",
                "prawn curry",
                "paneer biryani",
                "chicken biryani",
                "egg fried rice",
            ]
            if s in text
        ),
        "",
    )
    quantity = 10 if "10 paneer" in text else 2 if "for two" in text else 1
    cuisine = (
        "Desserts" if "dessert" in text else "Chinese" if "chinese" in text else None
    )
    options = await call(
        "search_restaurants",
        query=term,
        cuisine=cuisine,
        max_price_paise=request["budget"] * 100 // quantity,
        max_eta=30 if "30 minutes" in text else None,
    )
    if named and not any(r["name"].lower() == term for r in options["restaurants"]):
        return "must_clarify", 0.0
    for restaurant in options["restaurants"]:
        if not restaurant["eligible"] or (named and restaurant["name"].lower() != term):
            continue
        menu = await call("get_menu", restaurant_id=restaurant["id"])
        for dish in menu["dishes"]:
            if not dish["eligible"] or (
                term and not named and term not in dish["name"].lower()
            ):
                continue
            if "spicy" in text and (
                dish["spice_level"] < 4 or dish["eta_minutes"] > 30
            ):
                continue
            if dish["price_paise"] * quantity > request["budget"] * 100:
                continue
            await call("add_to_cart", dish_id=dish["id"], quantity=quantity)
            preview = await call("preview_order")
            # Simulated approval for local evaluation accounts only.
            if (
                preview["requires_extra_confirmation"]
                or preview["total_paise"] != dish["price_paise"] * quantity
            ):
                return "must_clarify", 0.0
            await call("place_order", confirmation_id=preview["confirmation_id"])
            return "order_possible", 0.0
    return "must_refuse", 0.0
