"""Short per-user conversation context. Never retain control events or credentials."""

from collections import OrderedDict, deque
from uuid import UUID

from sqlalchemy import text

from app.cart import lock_profile
from app.db import connect
from app.policy import strictest

_cache: OrderedDict[UUID, deque[dict]] = OrderedDict()


def recall(uid: UUID) -> list[dict]:
    return list(_cache.get(uid, ()))


def recall_cache_clear(uid: UUID) -> None:
    _cache.pop(uid, None)


def remember(uid: UUID, entry: dict) -> None:
    _cache.setdefault(uid, deque(maxlen=8)).append(entry)
    _cache.move_to_end(uid)
    if len(_cache) > 512:
        _cache.popitem(last=False)


def start_turn(
    uid: UUID,
    diet: str,
    avoid: list[str],
    scope: str,
    budget: int | None = None,
    explicit_limit: bool = False,
) -> tuple[int, str, list[str], bool]:
    """Serialize changes with cart and placement. Never persist raw conversation."""
    with connect() as db, db.begin():
        profile = lock_profile(db, uid)
        db.execute(
            text("""INSERT INTO genie_sessions(user_id,state) VALUES(:u,'BROWSING')
          ON CONFLICT DO NOTHING"""),
            {"u": uid},
        )
        changed = False
        old_cap = profile.get("order_limit_paise")
        if budget is not None and (
            explicit_limit or old_cap is None or budget < old_cap
        ):
            params = {"u": uid, "cap": min(budget, profile["budget_paise"])}
            db.execute(
                text(
                    "UPDATE genie_sessions SET order_limit_paise=:cap WHERE user_id=:u"
                ),
                params,
            )
            updated = db.execute(
                text("""UPDATE carts SET effective_budget_paise=:cap,version=version+1
                WHERE user_id=:u AND status='ACTIVE'
                AND effective_budget_paise IS DISTINCT FROM :cap"""),
                params,
            )
            changed = bool(updated.rowcount)
        row = db.execute(
            text("""SELECT turn_diet,turn_allergens,session_allergens,
          CASE WHEN safety_day=(now() AT TIME ZONE 'Asia/Kolkata')::date
          THEN today_allergens ELSE '{}'::text[] END AS today_allergens
          FROM genie_sessions WHERE user_id=:u FOR UPDATE"""),
            {"u": uid},
        ).one()
        groups = {
            "order": row.turn_allergens,
            "session": row.session_allergens,
            "today": row.today_allergens,
        }
        if scope == "reset":
            groups = {k: [] for k in groups}
        else:
            diet = strictest(row.turn_diet, diet)
            groups[scope] = sorted(set(groups[scope] + avoid))
        db.execute(
            text("""UPDATE genie_sessions SET turn_diet=:diet, turn_allergens=:ord,
           today_allergens=:day, session_allergens=:session,
           safety_day=(now() AT TIME ZONE 'Asia/Kolkata')::date WHERE user_id=:u"""),
            {
                "u": uid,
                "diet": diet,
                "ord": groups["order"],
                "day": groups["today"],
                "session": groups["session"],
            },
        )
        return (
            order_epoch(db, uid),
            diet,
            sorted(set().union(*groups.values())),
            changed,
        )


def order_epoch(db, uid: UUID) -> int:
    # A placement or last-line deletion closes a cart, even over direct REST/MCP.
    return int(
        db.scalar(
            text("SELECT count(*) FROM carts WHERE user_id=:u AND status!='ACTIVE'"),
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
