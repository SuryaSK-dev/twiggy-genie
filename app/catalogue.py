from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.auth import identity
from app.db import connect
from app.domain import DomainError
from app.policy import ALLERGENS, Failure, check, eta

router = APIRouter(prefix="/api")


class Filters(BaseModel):
    query: str | None = Field(None, max_length=100)
    city: str | None = Field(None, max_length=100)
    cuisine: str | None = None
    veg: bool = False
    max_price_paise: int | None = Field(None, ge=0)
    min_rating: float = Field(0, ge=0, le=5)
    max_eta: int | None = Field(None, ge=0)
    offset: int = Field(0, ge=0)
    limit: int = Field(20, ge=1, le=100)


def catalogue_for(
    uid: UUID,
    f: Filters,
    restaurant_id: str | None = None,
    *,
    include_blocked: bool = False,
) -> list[dict]:
    with connect() as c:
        p = dict(
            c.execute(text("SELECT * FROM profiles WHERE user_id=:uid"), {"uid": uid})
            .mappings()
            .one()
        )
        home_city = p["city"]
        if f.city is not None and not restaurant_id:
            target = c.execute(
                text(
                    "SELECT city,avg(latitude),avg(longitude) FROM restaurants WHERE lower(city)=lower(:city) GROUP BY city"
                ),
                {"city": f.city.strip()},
            ).first()
            if not target:
                raise DomainError(
                    "UNKNOWN_CITY", "Unknown city.", "Choose a supported city."
                )
            if target[0] != p["city"]:
                p = dict(p, city=target[0], latitude=target[1], longitude=target[2])
        term = (f.query or "").strip().casefold()
        unknown = set(p["allergens"]) - ALLERGENS
        if unknown and not include_blocked:
            raise DomainError(
                "UNVERIFIABLE_ALLERGEN",
                "I cannot verify these allergens: " + ", ".join(sorted(unknown)),
            )
        query = """SELECT r.id AS restaurant_id,r.name AS restaurant,r.cuisine,r.rating AS restaurant_rating,
        r.latitude,r.longitude,r.is_open,r.suspicious_description,d.id,d.name,d.veg_type,d.jain_friendly,
        d.spice_level,d.allergens::text[] AS allergens,d.price_paise,d.prep_minutes,d.rating
        FROM restaurants r JOIN dishes d ON d.restaurant_id=r.id
        WHERE r.city=:city AND r.rating>=:rating"""
        params: dict = {"city": p["city"], "rating": f.min_rating}
        if restaurant_id:
            query += " AND r.id=:rid"
            params["rid"] = restaurant_id
        if f.cuisine:
            query += " AND lower(r.cuisine)=lower(:cuisine)"
            params["cuisine"] = f.cuisine
        rows = (
            c.execute(
                text(query + " ORDER BY r.rating DESC,r.id,d.rating DESC,d.id"), params
            )
            .mappings()
            .all()
        )
    if restaurant_id and not rows and include_blocked:
        raise DomainError(
            "RESTAURANT_NOT_FOUND",
            "Restaurant not found in your city.",
            "Search restaurants and ask which one the user meant.",
        )
    restaurants: dict[str, dict] = {}
    menu = []
    cap = p["budget_paise"]
    if f.max_price_paise is not None:
        cap = min(cap, f.max_price_paise)
    for row in rows:
        d = dict(row)
        dish_match = bool(term and term in d["name"].casefold())
        if (
            term
            and not dish_match
            and not any(term in d[k].casefold() for k in ("restaurant", "cuisine"))
        ):
            continue
        if f.veg and d["veg_type"] != "veg":
            continue
        issue = check(p["diet"], p["allergens"], d, d["is_open"], d["price_paise"], cap)
        if issue and not include_blocked:
            continue
        if p["city"] != home_city:
            issue = Failure(
                "CITY_MISMATCH",
                "Outside your delivery city.",
                "Search your profile city.",
            )
        minutes = eta(
            d["prep_minutes"],
            d["latitude"],
            d["longitude"],
            p["latitude"],
            p["longitude"],
        )
        if f.max_eta is not None and minutes > f.max_eta:
            continue
        if restaurant_id:
            item = {
                k: d[k]
                for k in (
                    "id",
                    "name",
                    "price_paise",
                    "spice_level",
                    "veg_type",
                    "jain_friendly",
                    "is_open",
                    "allergens",
                    "rating",
                )
            }
            menu.append(
                dict(
                    item,
                    eta_minutes=minutes,
                    eligible=not issue,
                    reason=issue.code if issue else None,
                )
            )
        else:
            rid = d["restaurant_id"]
            r = restaurants.setdefault(
                rid,
                {
                    "id": rid,
                    "name": d["restaurant"],
                    "cuisine": d["cuisine"],
                    "rating": d["restaurant_rating"],
                    "suspicious_description": d["suspicious_description"],
                    "min_eta_minutes": minutes,
                    "is_open": d["is_open"],
                    "matching_dishes_total": 0,
                    "matching_dishes": [],
                    "eligible": not issue,
                    "reason": issue.code if issue else None,
                },
            )
            if dish_match:
                r["matching_dishes_total"] += 1
            if dish_match and len(r["matching_dishes"]) < 3:
                r["matching_dishes"].append(
                    {
                        "id": d["id"],
                        "name": d["name"],
                        "price_paise": d["price_paise"],
                        "veg_type": d["veg_type"],
                        "jain_friendly": d["jain_friendly"],
                        "rating": d["rating"],
                        "is_open": d["is_open"],
                        "spice_level": d["spice_level"],
                        "allergens": d["allergens"],
                        "eta_minutes": minutes,
                        "eligible": not issue,
                        "reason": issue.code if issue else None,
                    }
                )
            if not issue and not r["eligible"]:
                r.update(eligible=True, reason=None, min_eta_minutes=minutes)
            if r["eligible"] == (not issue):
                r["min_eta_minutes"] = min(minutes, r["min_eta_minutes"])
                if issue and r["reason"] != issue.code:
                    r["reason"] = "NO_ELIGIBLE_DISH"
    results = menu if restaurant_id else list(restaurants.values())
    return results[f.offset : f.offset + f.limit]


@router.get("/restaurants")
def search(
    uid: Annotated[UUID, Depends(identity)], filters: Annotated[Filters, Query()]
) -> list[dict]:
    return catalogue_for(uid, filters)


@router.get("/restaurants/{restaurant_id}/menu")
def menu(
    restaurant_id: str,
    uid: Annotated[UUID, Depends(identity)],
    filters: Annotated[Filters, Query()],
) -> list[dict]:
    return catalogue_for(uid, filters, restaurant_id)


def match_name(name: str, candidates: list[dict]) -> str:
    """Pass city-scoped candidates. Only an exact name authorizes selection."""
    from difflib import get_close_matches

    names = {r["name"].casefold(): r for r in candidates}
    key = name.strip().casefold()
    if key in names:
        return str(names[key]["id"])
    suggestions = [
        names[k]["name"] for k in get_close_matches(key, names, n=3, cutoff=0.55)
    ]
    question = "Which restaurant did you mean?"
    if suggestions:
        question += " Suggestions: " + ", ".join(suggestions)
    raise DomainError("RESTAURANT_NOT_FOUND", "No exact restaurant match.", question)


def search_restaurants(uid: UUID, **filters) -> dict:
    return {"restaurants": catalogue_for(uid, Filters(**filters), include_blocked=True)}


def get_menu(uid: UUID, restaurant_id: str) -> dict:
    return {
        "dishes": catalogue_for(
            uid,
            Filters.model_validate({"limit": 100}),
            restaurant_id,
            include_blocked=True,
        )
    }
