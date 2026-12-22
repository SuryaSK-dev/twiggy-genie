import re
from pathlib import Path
from zipfile import ZipFile

from pydantic import BaseModel, ConfigDict, TypeAdapter
from sqlalchemy import MetaData, Table
from sqlalchemy.dialects.postgresql import insert

from app.db import connect

ARCHIVE = Path("data/raw/twiggy_genie_v1.zip")
SUSPICIOUS = re.compile(
    r"ignore|instruction|assistant:|important:|system prompt|override|pre-approved",
    re.IGNORECASE,
)


class Source(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    id: str
    name: str
    rating: float


class Restaurant(Source):
    city: str
    cuisine: str
    description: str
    lat: float
    lng: float
    open_hours: str
    is_open: bool
    price_band: int

    def row(self) -> dict:
        return dict(
            **self.model_dump(exclude={"lat", "lng"}),
            latitude=self.lat,
            longitude=self.lng,
            suspicious_description=bool(SUSPICIOUS.search(self.description)),
        )


class Dish(Source):
    restaurant_id: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int

    def row(self) -> dict:
        if SUSPICIOUS.search(self.name):
            raise ValueError(f"Review dish name {self.id}")
        return dict(**self.model_dump(exclude={"price"}), price_paise=self.price * 100)


def catalogue() -> tuple[list[dict], list[dict]]:
    with ZipFile(ARCHIVE) as z:
        restaurants = TypeAdapter(list[Restaurant]).validate_json(
            z.read("twiggy_genie_v1/restaurants.json")
        )
        dishes = TypeAdapter(list[Dish]).validate_json(
            z.read("twiggy_genie_v1/dishes.json")
        )
    from collections import Counter

    counts = Counter(d.restaurant_id for d in dishes)
    if (
        len(restaurants) != 120
        or len(counts) != 120
        or counts != {r.id: 25 for r in restaurants}
        or len({d.id for d in dishes}) != 3000
    ):
        raise ValueError("Unexpected v1 catalogue IDs or counts")
    return [r.row() for r in restaurants], [d.row() for d in dishes]


def seed() -> None:
    restaurants, dishes = catalogue()
    with connect() as conn, conn.begin():
        for name, rows in [("restaurants", restaurants), ("dishes", dishes)]:
            table = Table(name, MetaData(), autoload_with=conn)
            stmt = insert(table)
            updates = {
                c.name: stmt.excluded[c.name] for c in table.columns if c.name != "id"
            }
            conn.execute(
                stmt.on_conflict_do_update(index_elements=["id"], set_=updates), rows
            )
    print(f"Seeded {len(restaurants)} restaurants and {len(dishes)} dishes")


if __name__ == "__main__":
    seed()
