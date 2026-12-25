import asyncio
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from app.db import connect
from app.domain import DomainError
from app.genie.agent import channel, follow_up, invoke
from app.policy import IST

EDGES = {
    "BROWSING": {"CART_READY", "CANCEL_PENDING"},
    "CART_READY": {"PREVIEW_SHOWN", "CANCEL_PENDING"},
    "PREVIEW_SHOWN": {"AWAITING_CONSENT"},
    "AWAITING_CONSENT": {"HIGH_VALUE_AWAITING_AMOUNT", "PLACED"},
    "HIGH_VALUE_AWAITING_AMOUNT": {"PLACED"},
    "PLACED": {"BROWSING", "CANCEL_PENDING"},
    "CANCEL_PENDING": {"BROWSING"},
}
locks = [asyncio.Lock() for _ in range(64)]


def transition(old: str, new: str) -> str:
    if new not in EDGES.get(old, set()):
        raise DomainError(
            "INVALID_STATE", "Consent cannot be applied.", "Refresh the cart."
        )
    return new


def state(uid: UUID, action: str = "read", cid: UUID | None = None) -> dict:
    with connect() as c, c.begin():

        def query(sql, **kw):
            return c.execute(text(sql), {"u": uid, **kw})

        query(
            "INSERT INTO genie_sessions(user_id,state) VALUES(:u,'BROWSING') ON CONFLICT DO NOTHING"
        )
        s = (
            query("SELECT * FROM genie_sessions WHERE user_id=:u FOR UPDATE")
            .mappings()
            .one()
        )
        active = query(
            "SELECT id FROM carts WHERE user_id=:u AND status='ACTIVE'"
        ).scalar()
        initial = "CART_READY" if active else "BROWSING"
        current, pending, deadline = s["state"], s["pending"], s["deadline"]
        now = datetime.now(UTC)

        def save(name, key=None, expiry=None):
            query(
                "UPDATE genie_sessions SET state=:s,pending=:k,deadline=:d WHERE user_id=:u",
                s=name,
                k=key,
                d=expiry,
            )
            result = {"state": name, "confirmation_id": key, "expires_at": expiry}
            if action == "read" and cid is None:
                avoid = set(s["turn_allergens"] + s["session_allergens"])
                if s["safety_day"] == now.astimezone(IST).date():
                    avoid.update(s["today_allergens"])
                result["temporary_restrictions"] = {
                    "diet": None if s["turn_diet"] == "nonveg" else s["turn_diet"],
                    "allergens": sorted(avoid),
                }
            return result

        if action == "reset":
            return save(initial)
        if action == "cancel_request":
            return save(
                transition(initial, "CANCEL_PENDING"), cid, now + timedelta(minutes=5)
            )
        if current == "CANCEL_PENDING" and deadline > now and action != "preview":
            return save(current, pending, deadline)
        # A retry can recover an already committed result without touching a newer cart.
        if action == "read" and cid is not None:
            order = query(
                "SELECT id FROM orders WHERE user_id=:u AND confirmation_id=:id",
                id=cid,
            ).scalar()
            if order:
                if pending == cid:
                    save(transition("PLACED", "BROWSING"))
                return {
                    "state": "PLACED",
                    "confirmation_id": cid,
                    "expires_at": None,
                    "order_id": order,
                }
        latest = (
            query("""SELECT q.id,q.expires_at,q.total_paise,q.requires_extra_confirmation,
            LEAST(a.effective_budget_paise,p.budget_paise) AS effective_budget_paise
            FROM order_confirmations q JOIN carts a ON a.id=q.cart_id AND a.user_id=q.user_id
            JOIN profiles p ON p.user_id=q.user_id
            WHERE q.user_id=:u AND a.status='ACTIVE' AND a.version=q.cart_version
            ORDER BY q.created_at DESC,q.id DESC LIMIT 1""")
            .mappings()
            .first()
        )
        if not latest or latest["expires_at"] <= now:
            return save(initial)
        if action == "preview" and cid == latest["id"]:
            current = transition(initial, "PREVIEW_SHOWN")
            pending = cid
        if pending != latest["id"] or current not in {
            "PREVIEW_SHOWN",
            "AWAITING_CONSENT",
            "HIGH_VALUE_AWAITING_AMOUNT",
        }:
            return save(initial)
        if cid == pending and action in {"shown", "high"}:
            current = transition(
                current,
                "AWAITING_CONSENT"
                if action == "shown"
                else "HIGH_VALUE_AWAITING_AMOUNT",
            )
        return {
            **save(current, pending, latest["expires_at"]),
            "total_paise": latest["total_paise"],
            "effective_budget_paise": latest["effective_budget_paise"],
            "requires_extra_confirmation": latest["requires_extra_confirmation"],
        }


async def read(uid, *args):
    return await run_in_threadpool(state, uid, *args)


async def request(session, uid, name, args, message):
    async with locks[uid.int % 64]:
        if name == "request_cancel":
            oid = UUID(args["order_id"])
            if str(oid) not in message or "cancel" not in message.lower():
                raise DomainError(
                    "CLARIFY", "Which order should I cancel?", "Specify the order ID."
                )
            order = await invoke(session, "track_order", order_id=str(oid))
            if not order["can_cancel"]:
                raise DomainError(
                    "CANCELLATION_CLOSED", "Cannot cancel.", "Track order."
                )
            yield "awaiting_consent", await read(uid, "cancel_request", oid)
            return
        quote = await invoke(session, "preview_order")
        cid = UUID(quote["confirmation_id"])
        review = await read(uid, "preview", cid)
        if review["confirmation_id"] != cid:
            raise DomainError("INVALID_CONSENT", "Cart changed.", "Preview again.")
        yield (
            "preview",
            {**quote, "effective_budget_paise": review["effective_budget_paise"]},
        )
        yield "awaiting_consent", await read(uid, "shown", cid)


async def consent(uid, credential, cid, decision, amount):
    async with locks[uid.int % 64]:
        s = await read(uid, "read", cid)
        if s["confirmation_id"] != cid:
            raise DomainError(
                "INVALID_CONSENT", "No matching pending confirmation.", "Preview again."
            )
        if s["state"] == "PLACED":
            return s
        if decision == "decline":
            return await read(uid, "reset")
        if s["state"] == "CANCEL_PENDING":
            if decision != "cancel":
                raise DomainError(
                    "INVALID_CONSENT",
                    "Cancellation requires explicit approval.",
                    "Confirm cancellation.",
                )
            async with channel(credential) as session:
                result = await invoke(session, "cancel_order", order_id=str(cid))
            await read(uid, "reset")
            return result
        if decision != "approve":
            raise DomainError(
                "INVALID_CONSENT", "Expected approval.", "Review the preview."
            )
        if s["state"] == "AWAITING_CONSENT" and s["requires_extra_confirmation"]:
            return await read(uid, "high", cid)
        transition(s["state"], "PLACED")
        if s["requires_extra_confirmation"] and amount != s["total_paise"]:
            raise DomainError(
                "AMOUNT_REQUIRED", "Exact paise required.", "Confirm the preview total."
            )
        async with channel(credential) as session:
            result = await invoke(
                session,
                "place_order",
                confirmation_id=str(cid),
                acknowledge_total_paise=amount,
            )
        return {**result, **await read(uid, "read", cid)}


async def typed_reply(uid, credential, message, review_id):
    """Only the raw authenticated chat request can enter this path."""
    if "?" in message:
        return None
    word = follow_up(message)
    match = re.fullmatch(
        r"(?:rs\.?\s*|₹\s*)?([0-9]{1,17}|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.([0-9]{1,2}))?",
        message.strip().casefold(),
    )
    if word not in {"yes", "no"} and not match:
        return None
    s = await read(uid)
    state = s["state"]
    cid = s["confirmation_id"]
    if not cid or state not in {
        "AWAITING_CONSENT",
        "HIGH_VALUE_AWAITING_AMOUNT",
        "CANCEL_PENDING",
    }:
        return None
    if match and state != "HIGH_VALUE_AWAITING_AMOUNT":
        return None
    if review_id is not ... and review_id != cid:
        return {"state": "STALE"}
    if word == "no":
        await consent(uid, credential, cid, "decline", None)
        return {"state": "DECLINED"}
    amount = None
    if state == "HIGH_VALUE_AWAITING_AMOUNT":
        if match:
            amount = int(match[1].replace(",", "")) * 100 + int(
                (match[2] or "").ljust(2, "0")
            )
        if amount != s["total_paise"]:
            return s
    decision = "cancel" if state == "CANCEL_PENDING" else "approve"
    return await consent(uid, credential, cid, decision, amount)
