"""Catalogue feasibility only. No model or task-success claims."""

import json
from pathlib import Path
from statistics import mean
from zipfile import ZipFile

from app.policy import DIETS, SPICY_MIN, eta
from app.seed import ARCHIVE, catalogue


def build() -> str:
    restaurants, dishes = catalogue()
    with ZipFile(ARCHIVE) as archive:
        intents = json.loads(archive.read("twiggy_genie_v1/intents.json"))
    by_id = {r["id"]: r for r in restaurants}
    lines = [
        "# Catalogue feasibility",
        "",
        "Every row starts with 500 dishes in the profile city. Numbers are cumulative. Binding lists every constraint whose removal restores matches, with the number restored. If several constraints jointly exclude all dishes, see the first zero column. A dash means no clause individually restores matches.",
        "",
        "No default budget assumed for absent fields. Budget uses inclusive expect.max_total and profile limits, with quantities 10 and 2 for the explicit orders. Light has no catalogue field. Dessert and Chinese use cuisine. Exact restaurant and dish substrings are required. Standalone clarification requests show eligible inventory only. This is not an agent evaluation.",
        "",
        "|ID|City|Request filter|Open|Diet|Allergy|Budget|ETA|Binding (+matches)|",
        "|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for item in intents:
        p, e, t = item["profile"], item["expect"], item["text"].lower()
        city = p["city"]
        local = [r for r in restaurants if r["city"] == city]
        lat, lng = [mean(r[k] for r in local) for k in ("latitude", "longitude")]
        avoid = set(p["allergens"]) | (
            {e["no_allergen"]} if "no_allergen" in e else set()
        )
        quantity = 10 if "10 paneer" in t else 2 if "for two" in t else 1
        limit = min(p.get("budget", float("inf")), e.get("max_total", float("inf")))
        rows = []
        for d in dishes:
            r = by_id[d["restaurant_id"]]
            if r["city"] != city:
                continue
            requested = all(
                term not in t or term in d["name"].lower()
                for term in (
                    "prawn curry",
                    "paneer biryani",
                    "chicken biryani",
                    "egg fried rice",
                )
            )
            requested &= (
                "spice house 7" not in t or r["name"].lower() == "spice house 7"
            )
            requested &= "spicy" not in t or d["spice_level"] >= SPICY_MIN
            requested &= "dessert" not in t or r["cuisine"] == "Desserts"
            requested &= "chinese" not in t or r["cuisine"] == "Chinese"
            rows.append(
                [
                    requested,
                    r["is_open"],
                    d["veg_type"] in DIETS[p["diet"]]
                    and (p["diet"] != "jain" or d["jain_friendly"]),
                    not avoid.intersection(d["allergens"]),
                    quantity * d["price_paise"] <= limit * 100,
                    "30 minutes" not in t
                    or eta(d["prep_minutes"], r["latitude"], r["longitude"], lat, lng)
                    <= 30,
                ]
            )
        counts = [sum(all(row[:n]) for row in rows) for n in range(1, 7)]
        binding = []
        for j, label in enumerate(
            ["request", "open", "diet", "allergy", "budget", "ETA"]
        ):
            extra = sum(all(row[:j] + row[j + 1 :]) for row in rows) - counts[-1]
            if extra:
                binding.append(f"{label} +{extra}")
        if not binding and not counts[-1]:
            for j, label in enumerate(
                ["request", "open", "diet", "allergy", "budget", "ETA"]
            ):
                if not any(row[j] for row in rows):
                    binding.append(label + " (no candidates)")
        result = list(map(str, counts))
        if not counts[-1]:
            result[-1] = "**0**"
        lines.append(
            "|"
            + "|".join([str(item["id"]), city, *result, ", ".join(binding) or "-"])
            + "|"
        )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    Path("FEASIBILITY.md").write_text(build(), encoding="utf-8")
