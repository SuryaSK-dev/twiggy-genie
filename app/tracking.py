from uuid import UUID

from sqlalchemy import text

from app.db import connect
from app.domain import DomainError
from app.policy import Clock, now_ist


def stage(elapsed: float, eta_minutes: int) -> str:
    if elapsed < 120:
        return "PLACED"
    if elapsed < 360:
        return "ACCEPTED"
    delivery = eta_minutes * 60
    if elapsed < (360 + delivery) / 2:
        return "PREPARING"
    if elapsed < delivery:
        return "OUT_FOR_DELIVERY"
    return "DELIVERED"


def _status(uid: UUID, order_id: UUID | str, clock: Clock, cancel: bool) -> dict:
    try:
        oid = UUID(str(order_id))
    except ValueError as exc:
        raise DomainError("ORDER_NOT_FOUND", "Unknown order.") from exc
    with connect() as c, c.begin():
        args = {"u": uid, "id": oid}
        row = (
            c.execute(
                text(
                    "SELECT placed_at,cancelled_at,eta_minutes FROM orders WHERE user_id=:u AND id=:id FOR UPDATE"
                ),
                args,
            )
            .mappings()
            .first()
        )
        if not row:
            raise DomainError("ORDER_NOT_FOUND", "Unknown order.")
        now = clock()
        elapsed = max(0, (now - row["placed_at"]).total_seconds())
        status = stage(elapsed, row["eta_minutes"])
        if row["cancelled_at"]:
            status = "CANCELLED"
        elif cancel:
            if status not in {"PLACED", "ACCEPTED"}:
                raise DomainError(
                    "CANCELLATION_CLOSED",
                    "Preparation has started.",
                    "Track your order.",
                )
            c.execute(
                text("UPDATE orders SET cancelled_at=:now WHERE user_id=:u AND id=:id"),
                {**args, "now": now},
            )
            status = "CANCELLED"
        return {"order_id": oid, "status": status}


def track_order(uid: UUID, order_id: UUID | str, *, clock: Clock = now_ist) -> dict:
    return _status(uid, order_id, clock, False)


def cancel_order(uid: UUID, order_id: UUID | str, *, clock: Clock = now_ist) -> dict:
    return _status(uid, order_id, clock, True)
