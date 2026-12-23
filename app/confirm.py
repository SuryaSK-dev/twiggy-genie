import hashlib
import json
from datetime import timedelta
from uuid import UUID

from sqlalchemy import text

from app.cart import active, lock_profile, read_cart
from app.db import connect
from app.domain import DomainError
from app.policy import Clock, now_ist


def snapshot(profile: dict, view: dict) -> dict:
    delivery = {k: profile[k] for k in ("city", "address", "latitude", "longitude")}
    constraints = {k: profile[k] for k in ("budget_paise", "diet", "allergens")}
    return dict(view, delivery=delivery, constraints=constraints)


def digest(data: dict) -> bytes:
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode()).digest()


def preview_order(uid: UUID, *, clock: Clock = now_ist) -> dict:
    with connect() as c, c.begin():
        p = lock_profile(c, uid)
        cart = active(c, uid)
        view = read_cart(c, p, cart)
        if not view["items"]:
            raise DomainError("EMPTY_CART", "Add an item before checkout.")
        data = snapshot(p, view)
        now = clock()
        result = (
            c.execute(
                text("""INSERT INTO order_confirmations
        (user_id,cart_id,cart_version,snapshot_hash,snapshot,total_paise,created_at,expires_at)
        VALUES(:u,:cart,:version,:hash,CAST(:data AS jsonb),:total,:now,:expiry)
        RETURNING id AS confirmation_id, expires_at, requires_extra_confirmation"""),
                {
                    "u": uid,
                    "cart": cart["id"],
                    "version": cart["version"],
                    "hash": digest(data),
                    "data": json.dumps(data),
                    "total": view["total_paise"],
                    "now": now,
                    "expiry": now + timedelta(minutes=5),
                },
            )
            .mappings()
            .one()
        )
        minutes = max(i["eta_minutes"] for i in view["items"])
        return {**view, **result, "eta_minutes": minutes, "eta": minutes}
