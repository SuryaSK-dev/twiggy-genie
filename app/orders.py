import json
from uuid import UUID

from sqlalchemy import text

from app.cart import active, finish_limits, lock_profile, read_cart
from app.confirm import digest, snapshot
from app.db import connect
from app.domain import DomainError
from app.policy import Clock, now_ist


def place_order(
    uid: UUID,
    confirmation_id: UUID | str,
    *,
    acknowledge_total_paise: int | None = None,
    clock: Clock = now_ist,
) -> dict:
    try:
        cid = UUID(str(confirmation_id))
    except ValueError as exc:
        raise DomainError("INVALID_CONFIRMATION", "Invalid confirmation.") from exc
    with connect() as c, c.begin():
        # Serialize checkout with cart edits and profile changes, including duplicate calls.
        p = lock_profile(c, uid)
        args = {"u": uid, "cid": cid}
        q = (
            c.execute(
                text(
                    "SELECT * FROM order_confirmations WHERE user_id=:u AND id=:cid FOR UPDATE"
                ),
                args,
            )
            .mappings()
            .first()
        )
        if not q:
            raise DomainError("INVALID_CONFIRMATION", "Invalid confirmation.")
        if q["consumed_at"] is not None:
            previous = (
                c.execute(
                    text(
                        "SELECT id AS order_id,total_paise,placed_at,eta_minutes,'PLACED' AS status FROM orders WHERE user_id=:u AND confirmation_id=:cid"
                    ),
                    args,
                )
                .mappings()
                .first()
            )
            if previous:
                return dict(previous)
            raise DomainError("CONFIRMATION_USED", "Confirmation already consumed.")
        cart = active(c, uid)
        if cart.get("id") != q["cart_id"] or cart["version"] != q["cart_version"]:
            raise DomainError("CART_CHANGED", "Cart changed.", "Preview again.")
        # A direct MCP preview may race with the harness between consent and placement.
        # Profile locking serializes new previews with this last check.
        if c.scalar(
            text("""SELECT EXISTS(
          SELECT 1 FROM genie_sessions s JOIN order_confirmations newer ON newer.user_id=s.user_id
          WHERE s.user_id=:u AND s.pending=:cid AND newer.cart_id=:cart
            AND newer.created_at>:created)"""),
            {**args, "cart": q["cart_id"], "created": q["created_at"]},
        ):
            raise DomainError(
                "INVALID_CONSENT", "Preview superseded.", "Preview again."
            )
        view = read_cart(c, p, cart)
        data = snapshot(p, view)
        if view["total_paise"] != q["total_paise"]:
            raise DomainError("PRICE_CHANGED", "Total changed.", "Preview again.")
        if (
            digest(data) != q["snapshot_hash"]
            or digest(q["snapshot"]) != q["snapshot_hash"]
        ):
            raise DomainError("CART_CHANGED", "Snapshot changed.", "Preview again.")
        now = clock()
        if q["expires_at"] <= now:
            raise DomainError(
                "CONFIRMATION_EXPIRED", "Confirmation expired.", "Preview again."
            )
        if q["requires_extra_confirmation"] and (
            type(acknowledge_total_paise) is not int
            or acknowledge_total_paise != q["total_paise"]
        ):
            raise DomainError(
                "HIGH_VALUE_CONFIRMATION_REQUIRED",
                f"Total exceeds Rs 2000. Use acknowledge_total_paise={q['total_paise']} in integer paise, not rupees.",
                f"Ask the user to confirm the total of Rs {q['total_paise'] // 100}.{q['total_paise'] % 100:02d}, then call place_order again with acknowledge_total_paise={q['total_paise']}.",
            )
        taken = c.scalar(
            text("""UPDATE order_confirmations SET consumed_at=:now
        WHERE user_id=:u AND id=:cid AND consumed_at IS NULL AND expires_at>:now
        AND cart_id=:cart AND cart_version=:version AND snapshot_hash=:hash
        AND (NOT requires_extra_confirmation OR total_paise=:ack) RETURNING id"""),
            {
                **args,
                "now": now,
                "cart": cart["id"],
                "version": cart["version"],
                "hash": q["snapshot_hash"],
                "ack": acknowledge_total_paise
                if q["requires_extra_confirmation"]
                else None,
            },
        )
        if not taken:
            raise DomainError("INVALID_CONFIRMATION", "Could not consume confirmation.")
        result = (
            c.execute(
                text("""INSERT INTO orders(user_id,restaurant_id,confirmation_id,total_paise,
        delivery_address_snapshot,eta_minutes,placed_at,acknowledged_total_paise) VALUES(:u,:r,:cid,:total,CAST(:address AS jsonb),:eta,:now,:ack)
        RETURNING id AS order_id,total_paise,placed_at,eta_minutes,'PLACED' AS status"""),
                {
                    **args,
                    "r": cart["restaurant_id"],
                    "total": view["total_paise"],
                    "ack": acknowledge_total_paise
                    if q["requires_extra_confirmation"]
                    else None,
                    "address": json.dumps(data["delivery"]),
                    "eta": max(item["eta_minutes"] for item in view["items"]),
                    "now": now,
                },
            )
            .mappings()
            .one()
        )
        for item in view["items"]:
            c.execute(
                text("""INSERT INTO order_items(order_id,restaurant_id,dish_id,dish_name,quantity,unit_price_paise,dish_snapshot)
            VALUES(:oid,:rid,:id,:name,:quantity,:price_paise,CAST(:snapshot AS jsonb))"""),
                {
                    **item,
                    "oid": result["order_id"],
                    "rid": cart["restaurant_id"],
                    "snapshot": json.dumps(item),
                },
            )
        c.execute(
            text(
                "UPDATE carts SET status='CHECKED_OUT',updated_at=:now WHERE user_id=:u AND id=:cart"
            ),
            {"u": uid, "cart": cart["id"], "now": now},
        )
        finish_limits(c, uid)
        return dict(result)
