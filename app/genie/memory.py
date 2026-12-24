"""Short per-user conversation context. Never retain control events or credentials."""

from collections import OrderedDict, deque
from uuid import UUID

from sqlalchemy import text

from app.db import connect

_cache: OrderedDict[UUID, deque[dict]] = OrderedDict()


def recall(uid: UUID) -> list[dict]:
    return list(_cache.get(uid, ()))


def remember(uid: UUID, entry: dict) -> None:
    _cache.setdefault(uid, deque(maxlen=8)).append(entry)
    _cache.move_to_end(uid)
    if len(_cache) > 512:
        _cache.popitem(last=False)


def order_epoch(uid: UUID) -> int:
    # A placement or last-line deletion closes a cart, even over direct REST/MCP.
    with connect() as db:
        return int(
            db.scalar(
                text(
                    "SELECT count(*) FROM carts WHERE user_id=:u AND status!='ACTIVE'"
                ),
                {"u": uid},
            )
            or 0
        )


def recent_orders(uid: UUID) -> list[str]:
    with connect() as db:
        return [
            str(v)
            for v in db.scalars(
                text("""SELECT id FROM orders WHERE user_id=:u
         AND placed_at>=now()-interval '24 hours' AND cancelled_at IS NULL
         ORDER BY placed_at DESC LIMIT 2"""),
                {"u": uid},
            )
        ]


def ordinal(turns: list[dict], index: int) -> tuple[str, str] | None:
    for turn in reversed(turns):
        for result in reversed(turn["results"]):
            data = result["data"]
            if "dishes" in data:
                rows = data["dishes"]
                answer = turn["assistant"].casefold()
                # Prefer choices explicitly enumerated in the reply, in presentation order.
                mentioned = [row for row in rows if row[0].casefold() in answer]
                if mentioned:
                    rows = sorted(
                        mentioned, key=lambda row: answer.index(row[0].casefold())
                    )
                else:
                    named = [row for row in rows if row[1].casefold() in answer]
                    if named:
                        named = [
                            r
                            for r in named
                            if not any(r[1] != x[1] and r[1] in x[1] for x in named)
                        ]
                        if len({r[1] for r in named}) != len(named):
                            return None
                        rows = sorted(
                            named, key=lambda row: answer.index(row[1].casefold())
                        )
                if index < len(rows) and result.get("restaurant_id"):
                    return result["restaurant_id"], rows[index][0]
                return None
            if "restaurants" in data:
                restaurants = data["restaurants"]
                if index < len(restaurants):
                    return restaurants[index]["id"], ""
                return None
    return None


def menu_for(turns: list[dict], dish_id: str) -> str | None:
    for turn in reversed(turns):
        for result in reversed(turn["results"]):
            data = result["data"]
            if any(d[0] == dish_id for d in data.get("dishes", [])):
                return result.get("restaurant_id")
            for r in data.get("restaurants", []):
                if any(d[0] == dish_id for d in r["matching_dishes"]):
                    return r["id"]
    return None


def usual(uid: UUID):
    """Count orders, not portions. Most recent purchase breaks ties."""
    with connect() as db:
        return db.execute(
            text("""
            SELECT i.restaurant_id, i.dish_id,
                   least(p.budget_paise, c.effective_budget_paise) AS cap
            FROM orders o JOIN order_items i ON i.order_id=o.id
            JOIN profiles p ON p.user_id=o.user_id
            LEFT JOIN carts c ON c.user_id=o.user_id AND c.status='ACTIVE'
            WHERE o.user_id=:u AND o.cancelled_at IS NULL
            GROUP BY i.restaurant_id,i.dish_id,p.budget_paise,c.effective_budget_paise
            ORDER BY count(distinct o.id) DESC,max(o.placed_at) DESC,i.dish_id
            LIMIT 1
        """),
            {"u": uid},
        ).first()
