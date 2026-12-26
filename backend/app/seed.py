"""Idempotent seed script loading restaurants.json and dishes.json with original IDs."""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.orm import Session

from app.config import DATA_DIR
from app.db import SessionLocal, init_db
from app.models import Dish, Restaurant


def seed_database(db: Session, data_dir: Path | None = None) -> tuple[int, int]:
    """Upsert all restaurants and dishes from JSON files, preserving original IDs."""
    base = data_dir or DATA_DIR
    restaurants_path = base / "restaurants.json"
    dishes_path = base / "dishes.json"

    restaurants_data = json.loads(restaurants_path.read_text(encoding="utf-8"))
    dishes_data = json.loads(dishes_path.read_text(encoding="utf-8"))

    for item in restaurants_data:
        existing = db.get(Restaurant, item["id"])
        if existing is None:
            db.add(
                Restaurant(
                    id=item["id"],
                    name=item["name"],
                    city=item["city"],
                    cuisine=item["cuisine"],
                    description=item.get("description", ""),
                    lat=float(item["lat"]),
                    lng=float(item["lng"]),
                    rating=float(item["rating"]),
                    open_hours=item["open_hours"],
                    is_open=bool(item["is_open"]),
                    price_band=int(item["price_band"]),
                )
            )
        else:
            existing.name = item["name"]
            existing.city = item["city"]
            existing.cuisine = item["cuisine"]
            existing.description = item.get("description", "")
            existing.lat = float(item["lat"])
            existing.lng = float(item["lng"])
            existing.rating = float(item["rating"])
            existing.open_hours = item["open_hours"]
            existing.is_open = bool(item["is_open"])
            existing.price_band = int(item["price_band"])

    db.flush()

    for item in dishes_data:
        allergens = [str(a).strip().lower() for a in item.get("allergens", []) if str(a).strip()]
        existing = db.get(Dish, item["id"])
        if existing is None:
            db.add(
                Dish(
                    id=item["id"],
                    restaurant_id=item["restaurant_id"],
                    name=item["name"],
                    veg_type=str(item["veg_type"]).strip().lower(),
                    jain_friendly=bool(item.get("jain_friendly", False)),
                    spice_level=int(item["spice_level"]),
                    allergens=allergens,
                    price=float(item["price"]),
                    prep_minutes=int(item["prep_minutes"]),
                    rating=float(item["rating"]),
                )
            )
        else:
            existing.restaurant_id = item["restaurant_id"]
            existing.name = item["name"]
            existing.veg_type = str(item["veg_type"]).strip().lower()
            existing.jain_friendly = bool(item.get("jain_friendly", False))
            existing.spice_level = int(item["spice_level"])
            existing.allergens = allergens
            existing.price = float(item["price"])
            existing.prep_minutes = int(item["prep_minutes"])
            existing.rating = float(item["rating"])

    db.commit()
    return len(restaurants_data), len(dishes_data)


def main() -> None:
    init_db()
    with SessionLocal() as db:
        r_count, d_count = seed_database(db)
        print(f"Seeded {r_count} restaurants and {d_count} dishes from {DATA_DIR}")


if __name__ == "__main__":
    main()
