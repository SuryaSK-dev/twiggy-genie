from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.auth import fail, identity
from app.db import connect
from app.policy import ALLERGENS, check, eta

router = APIRouter(prefix="/api")


class Filters(BaseModel):
    cuisine: str | None = None
    veg: bool = False
    max_price_paise: int | None = Field(None, ge=0)
    min_rating: float = Field(0, ge=0, le=5)
    max_eta: int | None = Field(None, ge=0)
    offset: int = Field(0, ge=0)
    limit: int = Field(20, ge=1, le=100)


def catalogue_for(
    uid: UUID, f: Filters, restaurant_id: str | None = None
) -> list[dict]:
    with connect() as c:
        p = (
            c.execute(text("SELECT * FROM profiles WHERE user_id=:uid"), {"uid": uid})
            .mappings()
            .one()
        )
        unknown = set(p["allergens"]) - ALLERGENS
        if unknown:
            raise fail(
                "UNVERIFIABLE_ALLERGEN",
                "I cannot verify these allergens: " + ", ".join(sorted(unknown)),
            )
        query = """SELECT r.id AS restaurant_id,r.name AS restaurant,r.cuisine,r.rating AS restaurant_rating,
        r.latitude,r.longitude,r.is_open,r.suspicious_description,d.id,d.name,d.veg_type,d.jain_friendly,
        d.spice_level,d.allergens::text[] AS allergens,d.price_paise,d.prep_minutes,d.rating
        FROM restaurants r JOIN dishes d ON d.restaurant_id=r.id
        WHERE r.city=:city AND r.is_open AND r.rating>=:rating"""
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
    restaurants: dict[str, dict] = {}
    menu = []
    cap = p["budget_paise"]
    if f.max_price_paise is not None:
        cap = min(cap, f.max_price_paise)
    for row in rows:
        d = dict(row)
        if f.veg and d["veg_type"] != "veg":
            continue
        if check(p["diet"], p["allergens"], d, d["is_open"], d["price_paise"], cap):
            continue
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
                    "allergens",
                    "rating",
                )
            }
            menu.append(dict(item, eta_minutes=minutes))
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
                },
            )
            r["min_eta_minutes"] = min(minutes, r["min_eta_minutes"])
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

    from app.domain import DomainError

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
