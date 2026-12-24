"""Compact only the provider copy. Keep the full sanitized tool result for validation."""

import json

FIELDS = (
    "id",
    "name",
    "price_paise",
    "veg_type",
    "spice_level",
    "eta_minutes",
    "eligible",
    "allergens",
)
MAX_CHARS = 3600


def eligible(d: dict) -> bool:
    return bool(d["eligible"]) and (
        "price_paise" not in d
        or all(d.get(k) is not None for k in ("allergens", "veg_type", "spice_level"))
    )


def ranked(items: list[dict]) -> list[dict]:
    return sorted(items, key=lambda item: not eligible(item))


def row(d: dict) -> list:
    return [d[key] for key in FIELDS[:-2]] + [
        eligible(d),
        None if d["allergens"] is None else ",".join(d["allergens"]),
    ]


def compact(data: dict) -> dict:
    entries: list[list | dict]
    if "dishes" in data:
        key = "dishes"
        entries = [row(d) for d in ranked(data[key])]
    elif "restaurants" in data:
        key = "restaurants"
        entries = [
            {
                **{
                    k: r[k]
                    for k in ("id", "name", "cuisine", "eligible", "min_eta_minutes")
                },
                "matching_dishes": [row(d) for d in ranked(r["matching_dishes"])],
            }
            for r in ranked(data[key])
        ]
    else:
        return data
    view: dict = {"dish_columns": list(FIELDS), key: []}
    for entry in entries:
        view[key].append(entry)
        if len(json.dumps(view)) > MAX_CHARS:
            view[key].pop()
            break
    return view
