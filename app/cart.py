from uuid import UUID

from sqlalchemy import Connection, text

from app.db import connect
from app.domain import DomainError
from app.policy import check, eta, strictest


def lock_profile(c: Connection, uid: UUID) -> dict:
    row = (
        c.execute(
            text("SELECT * FROM profiles WHERE user_id=:u FOR UPDATE"), {"u": uid}
        )
        .mappings()
        .first()
    )
    if not row:
        raise DomainError("UNAUTHORIZED", "Profile unavailable.", "Sign in again.")
    profile = dict(row)
    safety = c.execute(
        text("""SELECT turn_diet, order_limit_paise, session_allergens || turn_allergens ||
        CASE WHEN safety_day=(now() AT TIME ZONE 'Asia/Kolkata')::date
        THEN today_allergens ELSE '{}'::text[] END AS avoid
        FROM genie_sessions WHERE user_id=:u"""),
        {"u": uid},
    ).first()
    if safety:
        profile["order_limit_paise"] = safety.order_limit_paise
        profile["diet"] = strictest(profile["diet"], safety.turn_diet)
        if safety.avoid:
            profile["allergens"] = sorted(set(profile["allergens"] + safety.avoid))
    return profile


def finish_limits(c: Connection, uid: UUID) -> None:
    c.execute(
        text("""UPDATE genie_sessions SET turn_allergens='{}',turn_diet='nonveg',order_limit_paise=NULL
        WHERE user_id=:u"""),
        {"u": uid},
    )


def active(c: Connection, uid: UUID) -> dict:
    row = (
        c.execute(
            text("SELECT * FROM carts WHERE user_id=:u AND status='ACTIVE' FOR UPDATE"),
            {"u": uid},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else {}


def read_cart(c: Connection, p: dict, cart: dict, validate: bool = True) -> dict:
    if not cart:
        return {"items": [], "total_paise": 0}
    rows = (
        c.execute(
            text("""SELECT d.id,d.name,d.price_paise,d.veg_type,d.jain_friendly,d.allergens::text[] AS allergens,
    d.prep_minutes,i.quantity,r.is_open,r.city,r.latitude,r.longitude FROM carts a
    JOIN cart_items i ON a.id=i.cart_id JOIN dishes d ON d.id=i.dish_id
    JOIN restaurants r ON a.restaurant_id=r.id WHERE a.id=:id AND a.user_id=:user_id
    ORDER BY d.id FOR SHARE OF d,r"""),
            cart,
        )
        .mappings()
        .all()
    )
    total = sum(r["price_paise"] * r["quantity"] for r in rows)
    cap = p["budget_paise"]
    if cart["effective_budget_paise"] is not None:
        cap = min(cap, cart["effective_budget_paise"])
    items = []
    for row in rows:
        d = dict(row)
        if validate:
            if d["city"] != p["city"]:
                raise DomainError("CITY_MISMATCH", "Restaurant is outside your city.")
            issue = check(p["diet"], p["allergens"], d, d["is_open"], total, cap)
            if issue:
                raise DomainError(issue.code, issue.message, issue.suggested_next)
        minutes = eta(
            d["prep_minutes"],
            d["latitude"],
            d["longitude"],
            p["latitude"],
            p["longitude"],
        )
        items.append(
            {
                "id": d["id"],
                "name": d["name"],
                "quantity": d["quantity"],
                "price_paise": d["price_paise"],
                "eta_minutes": minutes,
            }
        )
    return {
        "cart_id": str(cart["id"]),
        "version": cart["version"],
        "restaurant_id": cart["restaurant_id"],
        "items": items,
        "total_paise": total,
    }


def view_cart(uid: UUID) -> dict:
    with connect() as c, c.begin():
        p = lock_profile(c, uid)
        return read_cart(c, p, active(c, uid), False)


def invalidate_preview(uid: UUID) -> bool:
    """Withdraw a review independently of whether a later edit succeeds."""
    with connect() as c, c.begin():
        lock_profile(c, uid)
        result = c.execute(
            text("""UPDATE carts a SET version=version+1 WHERE user_id=:u
        AND status='ACTIVE' AND EXISTS(SELECT 1 FROM order_confirmations q
        WHERE q.user_id=:u AND q.cart_id=a.id AND q.cart_version=a.version AND q.consumed_at IS NULL)"""),
            {"u": uid},
        )
        return bool(result.rowcount)


def mutate(
    uid: UUID,
    op: str,
    dish: str = "",
    qty: int = 1,
    *,
    replace_dish_id: str | None = None,
    expected_version: int | None = None,
) -> dict:
    if (
        op not in {"add", "set", "remove", "clear", "swap"}
        or type(qty) is not int
        or not 1 <= qty <= 2147483647
    ):
        raise DomainError("INVALID_INPUT", "Use a positive integer quantity.")
    with connect() as c, c.begin():
        p = lock_profile(c, uid)
        cart = active(c, uid)
        if op in {"add", "set", "remove", "swap"}:
            rid = c.scalar(
                text("SELECT restaurant_id FROM dishes WHERE id=:d FOR SHARE"),
                {"d": dish},
            )
            if not rid:
                raise DomainError("DISH_NOT_FOUND", "Unknown dish.")
            if cart and cart["restaurant_id"] != rid:
                raise DomainError(
                    "RESTAURANT_MISMATCH",
                    "One restaurant per cart.",
                    "Clear your cart before switching.",
                )
            if not cart and op != "add":
                raise DomainError("ITEM_NOT_FOUND", "Item is not in the cart.")
            if not cart:
                c.execute(
                    text("""INSERT INTO carts(user_id,restaurant_id,effective_budget_paise)
                        VALUES(:u,:r,:cap)"""),
                    {"u": uid, "r": rid, "cap": p.get("order_limit_paise")},
                )
                cart = active(c, uid)
        if not cart:
            if op == "clear":
                finish_limits(c, uid)
                return read_cart(c, p, cart)
            raise DomainError("EMPTY_CART", "Cart is empty.")
        args = {"u": uid, "id": cart["id"], "d": dish, "q": qty}
        if op == "swap":
            if (
                not replace_dish_id
                or replace_dish_id == dish
                or cart["version"] != expected_version
            ):
                raise DomainError(
                    "CART_CHANGED", "Check the original item and cart version."
                )
            args["old"] = replace_dish_id
            changed = c.execute(
                text("""UPDATE cart_items i SET dish_id=:d
                FROM carts a WHERE a.id=i.cart_id AND a.id=:id AND a.user_id=:u
                AND i.dish_id=:old AND i.quantity=:q AND NOT EXISTS
                (SELECT 1 FROM cart_items other WHERE other.cart_id=a.id AND other.dish_id=:d)"""),
                args,
            )
            if changed.rowcount != 1:
                raise DomainError(
                    "CART_CHANGED",
                    "Original line changed or replacement already present.",
                )
        elif op == "add":
            added = c.scalar(
                text("""INSERT INTO cart_items(cart_id,restaurant_id,dish_id,quantity)
            SELECT id,restaurant_id,:d,:q FROM carts WHERE id=:id AND user_id=:u
            ON CONFLICT(cart_id,dish_id) DO UPDATE SET quantity=cart_items.quantity+excluded.quantity
            WHERE cart_items.quantity<=2147483647-excluded.quantity RETURNING quantity"""),
                args,
            )
            if added is None:
                raise DomainError("INVALID_INPUT", "Quantity too large.")
        else:
            sql = (
                "UPDATE cart_items SET quantity=:q"
                if op == "set"
                else "DELETE FROM cart_items"
            )
            sql += (
                " WHERE cart_id IN (SELECT id FROM carts WHERE id=:id AND user_id=:u)"
            )
            if op != "clear":
                sql += " AND dish_id=:d"
            if not c.execute(text(sql), args).rowcount:
                raise DomainError("ITEM_NOT_FOUND", "Item is not in the cart.")
        c.execute(
            text("""UPDATE carts SET version=version+1,updated_at=now(),
        status=CASE WHEN EXISTS(SELECT 1 FROM cart_items WHERE cart_id=:id) THEN 'ACTIVE' ELSE 'ABANDONED' END
        WHERE id=:id AND user_id=:u"""),
            args,
        )
        remaining = active(c, uid)
        if not remaining:
            finish_limits(c, uid)
        return read_cart(c, p, remaining, op in {"add", "set", "swap"})


def add_to_cart(
    uid: UUID,
    dish_id: str,
    quantity: int = 1,
    mode: str = "add",
    replace_dish_id: str | None = None,
    expected_version: int | None = None,
) -> dict:
    if mode == "swap":
        return mutate(
            uid,
            mode,
            dish_id,
            quantity,
            replace_dish_id=replace_dish_id,
            expected_version=expected_version,
        )
    if mode not in ("add", "set", "remove") or type(quantity) is not int:
        raise DomainError("INVALID_INPUT", "Invalid mode or quantity.")
    if mode == "set" and quantity == 0:
        return remove_item(uid, dish_id)
    return mutate(uid, mode, dish_id, quantity)


def update_quantity(uid: UUID, dish_id: str, quantity: int) -> dict:
    return mutate(uid, "set", dish_id, quantity)


def remove_item(uid: UUID, dish_id: str) -> dict:
    return mutate(uid, "remove", dish_id)


def clear_cart(uid: UUID) -> dict:
    return mutate(uid, "clear")
