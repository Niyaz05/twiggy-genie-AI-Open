"""Single business-logic layer shared by REST API and MCP tools."""

from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
from datetime import datetime, time, timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app import config
from app.db import utcnow
from app.models import (
    AuthToken,
    Cart,
    CartItem,
    Dish,
    Feedback,
    Order,
    OrderConfirmation,
    OrderItem,
    Restaurant,
    User,
)
from app.schemas import (
    CancelOrderOut,
    CartItemOut,
    CartOut,
    DishOut,
    FeedbackOut,
    LocationUpdateOut,
    MenuOut,
    OrderItemOut,
    OrderOut,
    OrderTimelineStepOut,
    PreviewOrderOut,
    RestaurantOut,
    SearchRestaurantsOut,
    UserProfileOut,
    UsualItemOut,
)
from app.security import generate_token, hash_password, hash_token, verify_password

VALID_DIETS = {"veg", "jain", "eggetarian", "nonveg"}
CANCELLABLE_STATUSES = {"PLACED", "ACCEPTED"}

ALLERGEN_ALIASES: dict[str, str] = {
    "peanut": "peanut",
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "tree_nut": "tree_nut",
    "tree_nuts": "tree_nut",
    "treenut": "tree_nut",
    "treenuts": "tree_nut",
    "tree nut": "tree_nut",
    "tree nuts": "tree_nut",
    "nuts": "tree_nut",
    "nut": "tree_nut",
    "almond": "tree_nut",
    "almonds": "tree_nut",
    "cashew": "tree_nut",
    "cashews": "tree_nut",
    "dairy": "dairy",
    "milk": "dairy",
    "lactose": "dairy",
    "cheese": "dairy",
    "butter": "dairy",
    "paneer": "dairy",
    "gluten": "gluten",
    "wheat": "gluten",
    "egg": "egg",
    "eggs": "egg",
    "shellfish": "shellfish",
    "shell fish": "shellfish",
    "prawn": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "crab": "shellfish",
    "lobster": "shellfish",
    "soy": "soy",
    "soya": "soy",
    "soybean": "soy",
}


class ServiceError(Exception):
    """Domain error with stable code and HTTP status."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


# --- Normalization helpers ---


def normalize_allergen(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", raw.strip().lower()).replace("-", " ")
    if cleaned in ALLERGEN_ALIASES:
        return ALLERGEN_ALIASES[cleaned]
    underscored = cleaned.replace(" ", "_")
    if underscored in ALLERGEN_ALIASES:
        return ALLERGEN_ALIASES[underscored]
    return underscored


def normalize_allergens(items: list[str] | None) -> list[str]:
    if not items:
        return []
    seen: list[str] = []
    for item in items:
        norm = normalize_allergen(str(item))
        if norm and norm not in seen:
            seen.append(norm)
    return seen


def normalize_diet(raw: str | None) -> str:
    val = (raw or "nonveg").strip().lower()
    if val in {"vegetarian"}:
        val = "veg"
    elif val in {"egg", "eggitarian"}:
        val = "eggetarian"
    elif val in {"non-veg", "non_veg", "non veg"}:
        val = "nonveg"
    if val not in VALID_DIETS:
        raise ServiceError("INVALID_DIET", f"Diet must be one of: {', '.join(sorted(VALID_DIETS))}.")
    return val


def resolve_city_coords(city: str, lat: Optional[float] = None, lng: Optional[float] = None) -> tuple[float, float]:
    if lat is not None and lng is not None:
        return float(lat), float(lng)
    for known_city, coords in config.CITY_CENTRES.items():
        if known_city.lower() == city.strip().lower():
            return coords
    return config.CITY_CENTRES["Bengaluru"]


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def compute_travel_minutes(user: User, restaurant: Restaurant) -> float:
    dist_km = haversine_km(user.lat, user.lng, restaurant.lat, restaurant.lng)
    speed = max(config.DELIVERY_SPEED_KMH, 1.0)
    return (dist_km / speed) * 60.0


def compute_eta_minutes(user: User, restaurant: Restaurant, prep_minutes: int) -> int:
    travel = compute_travel_minutes(user, restaurant)
    return max(int(prep_minutes), int(round(prep_minutes + travel)))


def is_within_open_hours(open_hours: str, now_dt: datetime | None = None) -> bool:
    """Check whether current local time falls inside HH:MM-HH:MM (supports overnight)."""
    try:
        start_str, end_str = open_hours.strip().split("-", 1)
        sh, sm = [int(x) for x in start_str.split(":")]
        eh, em = [int(x) for x in end_str.split(":")]
        start_t = time(sh, sm)
        end_t = time(eh, em)
    except Exception:
        return True
    current_t = (now_dt or datetime.now()).time()
    if start_t <= end_t:
        return start_t <= current_t <= end_t
    # Overnight window (e.g. 18:00-02:00)
    return current_t >= start_t or current_t <= end_t


def check_restaurant_open(restaurant: Restaurant, now_dt: datetime | None = None) -> None:
    if not restaurant.is_open:
        raise ServiceError(
            "RESTAURANT_CLOSED",
            f"Restaurant '{restaurant.name}' ({restaurant.id}) is currently closed and not accepting orders.",
            status_code=400,
        )
    if config.CHECK_OPEN_HOURS and not is_within_open_hours(restaurant.open_hours, now_dt):
        raise ServiceError(
            "RESTAURANT_OUTSIDE_HOURS",
            f"Restaurant '{restaurant.name}' ({restaurant.id}) is outside open hours ({restaurant.open_hours}).",
            status_code=400,
        )


def is_diet_compatible(diet: str, dish: Dish) -> bool:
    d = normalize_diet(diet)
    if d == "nonveg":
        return True
    if d == "eggetarian":
        return dish.veg_type in {"veg", "egg"}
    if d == "veg":
        return dish.veg_type == "veg"
    if d == "jain":
        return dish.jain_friendly is True and dish.veg_type == "veg"
    return False


def find_allergen_conflicts(user_allergens: list[str], dish: Dish) -> list[str]:
    user_set = set(normalize_allergens(user_allergens))
    dish_set = set(normalize_allergens(dish.allergens or []))
    return sorted(user_set & dish_set)


def check_dish_allowed_for_user(user: User, dish: Dish) -> Optional[str]:
    """Return a human-readable block reason, or None if the dish is safe/allowed."""
    if not is_diet_compatible(user.diet, dish):
        if user.diet == "jain":
            return f"Not Jain-friendly (diet: jain, dish veg_type: {dish.veg_type})."
        return f"Violates diet '{user.diet}' (dish veg_type: {dish.veg_type})."
    conflicts = find_allergen_conflicts(user.allergens or [], dish)
    if conflicts:
        return f"Contains allergen(s): {', '.join(conflicts)}."
    return None


def compute_cart_hash(restaurant_id: str, items: list[CartItem]) -> str:
    canonical = {
        "restaurant_id": restaurant_id,
        "items": sorted(
            [[ci.dish_id, int(ci.quantity), round(float(ci.dish.price), 2)] for ci in items],
            key=lambda row: row[0],
        ),
    }
    encoded = json.dumps(canonical, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


# --- Auth & Profile ---


def round_coords(lat: float, lng: float) -> tuple[float, float]:
    """Round coordinates to 3 decimal places (~110m precision) for privacy."""
    return round(float(lat), 3), round(float(lng), 3)


def is_custom_location(user: User) -> bool:
    c_lat, c_lng = resolve_city_coords(user.city)
    return round_coords(user.lat, user.lng) != round_coords(c_lat, c_lng)


def cancel_pending_confirmations(db: Session, user: User) -> int:
    """Invalidate all unused order confirmations for a user (e.g. after location/city change)."""
    now = utcnow()
    rows = db.scalars(
        select(OrderConfirmation).where(
            OrderConfirmation.user_id == user.id,
            OrderConfirmation.used_at.is_(None),
            OrderConfirmation.expires_at >= now,
        )
    ).all()
    for conf in rows:
        conf.expires_at = now - timedelta(seconds=1)
    if rows:
        db.flush()
    return len(rows)


def find_nearest_dataset_city(db: Session, lat: float, lng: float) -> tuple[Optional[str], float]:
    """Find the nearest city from actual Restaurant coordinates in the database (no external API)."""
    restaurants = db.scalars(select(Restaurant)).all()
    if not restaurants:
        return None, float("inf")
    nearest_city: Optional[str] = None
    nearest_dist = float("inf")
    for r in restaurants:
        dist = haversine_km(lat, lng, r.lat, r.lng)
        if dist < nearest_dist:
            nearest_dist = dist
            nearest_city = r.city
    return nearest_city, round(nearest_dist, 2)


def user_to_out(user: User) -> UserProfileOut:
    r_lat, r_lng = round_coords(user.lat, user.lng)
    return UserProfileOut(
        id=user.id,
        email=user.email,
        name=user.name,
        address=user.address,
        city=user.city,
        lat=r_lat,
        lng=r_lng,
        location_is_custom=is_custom_location(user),
        diet=user.diet,
        allergens=list(user.allergens or []),
        budget=user.budget,
    )


def issue_token(db: Session, user: User, label: str | None = None) -> str:
    raw = generate_token()
    db.add(AuthToken(user_id=user.id, token_hash=hash_token(raw), label=label))
    db.commit()
    return raw


def authenticate_token(db: Session, raw_token: str) -> Optional[User]:
    if not raw_token:
        return None
    digest = hash_token(raw_token)
    stmt = (
        select(AuthToken)
        .options(selectinload(AuthToken.user))
        .where(AuthToken.token_hash == digest, AuthToken.revoked_at.is_(None))
    )
    record = db.scalar(stmt)
    return record.user if record else None


def signup_user(
    db: Session,
    *,
    email: str,
    password: str,
    name: str = "Guest",
    address: str = "City Centre",
    city: str = "Bengaluru",
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    diet: str = "nonveg",
    allergens: list[str] | None = None,
    budget: Optional[float] = None,
) -> tuple[User, str]:
    clean_email = email.strip().lower()
    existing = db.scalar(select(User).where(User.email == clean_email))
    if existing is not None:
        raise ServiceError("EMAIL_EXISTS", "An account with this email already exists.", status_code=409)
    norm_diet = normalize_diet(diet)
    norm_allergens = normalize_allergens(allergens)
    resolved_lat, resolved_lng = round_coords(*resolve_city_coords(city, lat, lng))
    user = User(
        email=clean_email,
        name=name.strip() or "Guest",
        password_hash=hash_password(password),
        address=address.strip() or f"{city} City Centre",
        city=city.strip(),
        lat=resolved_lat,
        lng=resolved_lng,
        diet=norm_diet,
        allergens=norm_allergens,
        budget=budget,
        is_eval=False,
    )
    db.add(user)
    db.flush()
    raw_token = generate_token()
    db.add(AuthToken(user_id=user.id, token_hash=hash_token(raw_token), label="signup"))
    db.commit()
    db.refresh(user)
    return user, raw_token


def login_user(db: Session, *, email: str, password: str) -> tuple[User, str]:
    clean_email = email.strip().lower()
    user = db.scalar(select(User).where(User.email == clean_email))
    if user is None or not verify_password(password, user.password_hash):
        raise ServiceError("INVALID_CREDENTIALS", "Invalid email or password.", status_code=401)
    token = issue_token(db, user, label="login")
    return user, token


def create_eval_user_and_token(
    db: Session,
    *,
    diet: str = "nonveg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: Optional[float] = None,
) -> tuple[User, str]:
    norm_diet = normalize_diet(diet)
    norm_allergens = normalize_allergens(allergens)
    clean_city = city.strip() or "Bengaluru"
    lat, lng = resolve_city_coords(clean_city)
    unique_id = secrets.token_hex(8)
    user = User(
        email=f"eval_{unique_id}@twiggy.local",
        name=f"Eval User {unique_id[:6]}",
        password_hash=hash_password(secrets.token_urlsafe(16)),
        address=f"{clean_city} City Centre",
        city=clean_city,
        lat=lat,
        lng=lng,
        diet=norm_diet,
        allergens=norm_allergens,
        budget=budget,
        is_eval=True,
    )
    db.add(user)
    db.flush()
    raw_token = generate_token()
    db.add(AuthToken(user_id=user.id, token_hash=hash_token(raw_token), label="eval"))
    db.commit()
    db.refresh(user)
    return user, raw_token


def update_profile(
    db: Session,
    user: User,
    *,
    name: Optional[str] = None,
    address: Optional[str] = None,
    city: Optional[str] = None,
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    diet: Optional[str] = None,
    allergens: Optional[list[str]] = None,
    budget: Optional[float] = None,
) -> User:
    old_city = user.city
    old_coords = round_coords(user.lat, user.lng)
    if name is not None:
        user.name = name.strip() or user.name
    if address is not None:
        user.address = address.strip() or user.address
    if city is not None:
        user.city = city.strip() or user.city
        if lat is None and lng is None:
            user.lat, user.lng = round_coords(*resolve_city_coords(user.city))
    if lat is not None and lng is not None:
        user.lat, user.lng = round_coords(lat, lng)
    elif lat is not None:
        user.lat = round(float(lat), 3)
    elif lng is not None:
        user.lng = round(float(lng), 3)
    if diet is not None:
        user.diet = normalize_diet(diet)
    if allergens is not None:
        user.allergens = normalize_allergens(allergens)
    if budget is not None:
        user.budget = float(budget)

    city_changed = user.city.strip().lower() != old_city.strip().lower()
    coords_changed = round_coords(user.lat, user.lng) != old_coords
    if city_changed or coords_changed:
        cancel_pending_confirmations(db, user)
    if city_changed:
        cart = _get_or_create_cart(db, user)
        for ci in list(cart.items):
            cart.items.remove(ci)
            db.delete(ci)
        cart.restaurant_id = None
        cart.updated_at = utcnow()

    db.commit()
    db.refresh(user)
    return user


MAX_SERVICE_DISTANCE_KM = 30.0


def set_user_location(
    db: Session,
    user: User,
    *,
    lat: float,
    lng: float,
    confirm_city_switch: bool = False,
) -> LocationUpdateOut:
    """Update authenticated user's rounded lat/lng using nearest dataset restaurant city."""
    r_lat, r_lng = round_coords(lat, lng)
    nearest_city, dist_km = find_nearest_dataset_city(db, r_lat, r_lng)

    if nearest_city is None or dist_km > MAX_SERVICE_DISTANCE_KM:
        shown_dist = round(dist_km, 1) if nearest_city is not None else None
        return LocationUpdateOut(
            status="out_of_range",
            changed=False,
            current_city=user.city,
            nearest_city=nearest_city,
            distance_km=shown_dist,
            message=(
                f"Your location is over {int(MAX_SERVICE_DISTANCE_KM)} km from all supported cities"
                + (f" (nearest: {nearest_city}, {shown_dist} km away)." if nearest_city else ".")
                + " Nothing was changed."
            ),
            user=user_to_out(user),
        )

    cart = _get_or_create_cart(db, user)
    cart_count = sum(ci.quantity for ci in cart.items)
    city_differs = nearest_city.lower() != user.city.strip().lower()

    if city_differs and not confirm_city_switch:
        extra = f" This will also clear your cart ({cart_count} item(s))." if cart_count > 0 else ""
        return LocationUpdateOut(
            status="needs_city_switch_confirmation",
            changed=False,
            current_city=user.city,
            nearest_city=nearest_city,
            distance_km=dist_km,
            cart_item_count=cart_count,
            message=(
                f"Your nearest supported city is {nearest_city} ({dist_km:.1f} km from a restaurant), "
                f"which differs from your current city ({user.city}). "
                f"Switch city? Any pending order confirmation will be cancelled.{extra}"
            ),
            user=user_to_out(user),
        )

    # Apply rounded coordinates; NEVER change the text delivery address!
    user.lat = r_lat
    user.lng = r_lng
    cancelled_count = cancel_pending_confirmations(db, user)
    cart_cleared = False

    if city_differs:
        user.city = nearest_city
        if cart.items:
            for ci in list(cart.items):
                cart.items.remove(ci)
                db.delete(ci)
            cart.restaurant_id = None
            cart.updated_at = utcnow()
            cart_cleared = True

    db.commit()
    db.refresh(user)

    parts = [f"Location updated for ETA estimates ({r_lat:.3f}, {r_lng:.3f}) in {user.city}."]
    if city_differs:
        parts.append(f"Switched city to {user.city}.")
    if cart_cleared:
        parts.append("Your cart was cleared because your city changed.")
    if cancelled_count > 0:
        parts.append("Pending order confirmation was cancelled.")

    return LocationUpdateOut(
        status="updated",
        changed=True,
        city_changed=city_differs,
        cart_cleared=cart_cleared,
        confirmations_cancelled=cancelled_count,
        current_city=user.city,
        nearest_city=nearest_city,
        distance_km=dist_km,
        cart_item_count=0 if cart_cleared else cart_count,
        message=" ".join(parts),
        user=user_to_out(user),
    )


def clear_user_location(db: Session, user: User) -> LocationUpdateOut:
    """Remove custom saved coordinates and revert to the current city's centre."""
    c_lat, c_lng = round_coords(*resolve_city_coords(user.city))
    user.lat = c_lat
    user.lng = c_lng
    cancelled_count = cancel_pending_confirmations(db, user)
    db.commit()
    db.refresh(user)
    msg = f"Saved coordinates removed. Using {user.city} city centre for ETA estimates."
    if cancelled_count > 0:
        msg += " Pending order confirmation was cancelled."
    return LocationUpdateOut(
        status="updated",
        changed=True,
        city_changed=False,
        cart_cleared=False,
        confirmations_cancelled=cancelled_count,
        current_city=user.city,
        nearest_city=user.city,
        distance_km=0.0,
        message=msg,
        user=user_to_out(user),
    )


def add_user_restrictions(
    db: Session,
    user: User,
    *,
    diet: Optional[str] = None,
    allergens: list[str] | None = None,
) -> User:
    """Persist dietary restrictions/allergens mentioned in chat (only tightens, never loosens)."""
    diet_strictness = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}
    changed = False
    if diet is not None:
        new_diet = normalize_diet(diet)
        if diet_strictness[new_diet] > diet_strictness.get(user.diet, 0):
            user.diet = new_diet
            changed = True
    if allergens:
        current = normalize_allergens(user.allergens or [])
        merged = list(current)
        for a in normalize_allergens(allergens):
            if a not in merged:
                merged.append(a)
                changed = True
        user.allergens = merged
    if changed:
        db.commit()
        db.refresh(user)
    return user


# --- Catalog ---


def _dish_to_out(user: User, restaurant: Restaurant, dish: Dish) -> DishOut:
    reason = check_dish_allowed_for_user(user, dish)
    return DishOut(
        id=dish.id,
        restaurant_id=dish.restaurant_id,
        name=dish.name,
        veg_type=dish.veg_type,
        jain_friendly=dish.jain_friendly,
        spice_level=dish.spice_level,
        allergens=list(dish.allergens or []),
        price=float(dish.price),
        prep_minutes=dish.prep_minutes,
        rating=float(dish.rating),
        eta_minutes=compute_eta_minutes(user, restaurant, dish.prep_minutes),
        is_allowed=reason is None,
        blocked_reason=reason,
    )


def _restaurant_to_out(
    user: User,
    restaurant: Restaurant,
    matching_dishes: list[DishOut] | None = None,
) -> RestaurantOut:
    dist = round(haversine_km(user.lat, user.lng, restaurant.lat, restaurant.lng), 2)
    dishes_list = matching_dishes or []
    eta_min = min((d.eta_minutes for d in dishes_list), default=None)
    # NOTE: restaurant.description is NEVER included (prompt-injection protection).
    return RestaurantOut(
        id=restaurant.id,
        name=restaurant.name,
        city=restaurant.city,
        cuisine=restaurant.cuisine,
        rating=float(restaurant.rating),
        open_hours=restaurant.open_hours,
        is_open=restaurant.is_open,
        price_band=restaurant.price_band,
        distance_km=dist,
        eta_minutes_min=eta_min,
        matching_dishes=dishes_list,
    )


def search_restaurants(
    db: Session,
    user: User,
    *,
    city: Optional[str] = None,
    cuisine: Optional[str] = None,
    veg: Optional[str] = None,
    max_price: Optional[float] = None,
    min_rating: Optional[float] = None,
    max_eta: Optional[int] = None,
    min_spice: Optional[int] = None,
    max_spice: Optional[int] = None,
    query: Optional[str] = None,
    include_closed: bool = False,
    limit: int = 12,
) -> SearchRestaurantsOut:
    target_city = (city or user.city).strip()
    stmt = (
        select(Restaurant)
        .options(selectinload(Restaurant.dishes))
        .where(Restaurant.city.ilike(target_city))
    )
    if cuisine:
        stmt = stmt.where(Restaurant.cuisine.ilike(f"%{cuisine.strip()}%"))
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= float(min_rating))
    if not include_closed:
        stmt = stmt.where(Restaurant.is_open.is_(True))

    restaurants = db.scalars(stmt).all()
    if config.CHECK_OPEN_HOURS and not include_closed:
        restaurants = [r for r in restaurants if is_within_open_hours(r.open_hours)]

    requested_diet = normalize_diet(veg) if veg else None
    q_lower = query.strip().lower() if query else None
    results: list[RestaurantOut] = []

    for r in restaurants:
        rest_name_match = q_lower is not None and (
            q_lower in r.name.lower() or q_lower in r.cuisine.lower()
        )
        matched_dishes: list[DishOut] = []
        for dish in r.dishes:
            # Always enforce user's saved allergens and diet for search results
            if check_dish_allowed_for_user(user, dish) is not None:
                continue
            if requested_diet and not is_diet_compatible(requested_diet, dish):
                continue
            if max_price is not None and float(dish.price) > float(max_price):
                continue
            if min_spice is not None and dish.spice_level < int(min_spice):
                continue
            if max_spice is not None and dish.spice_level > int(max_spice):
                continue
            eta = compute_eta_minutes(user, r, dish.prep_minutes)
            if max_eta is not None and eta > int(max_eta):
                continue
            if q_lower and not rest_name_match and q_lower not in dish.name.lower():
                continue
            matched_dishes.append(_dish_to_out(user, r, dish))

        if not matched_dishes:
            continue

        matched_dishes.sort(key=lambda d: (-d.rating, d.price, d.eta_minutes))
        results.append(_restaurant_to_out(user, r, matched_dishes[:6]))

    results.sort(key=lambda r: (-r.rating, r.eta_minutes_min or 999))
    limited = results[: max(1, min(limit, 50))]
    return SearchRestaurantsOut(city=target_city, count=len(limited), restaurants=limited)


def get_menu(
    db: Session,
    user: User,
    restaurant_id: str,
    *,
    only_allowed: bool = False,
) -> MenuOut:
    stmt = (
        select(Restaurant)
        .options(selectinload(Restaurant.dishes))
        .where(Restaurant.id == restaurant_id.strip().upper())
    )
    restaurant = db.scalar(stmt)
    if restaurant is None:
        raise ServiceError("RESTAURANT_NOT_FOUND", f"Restaurant '{restaurant_id}' not found.", status_code=404)

    dishes_out = [_dish_to_out(user, restaurant, d) for d in restaurant.dishes]
    if only_allowed:
        dishes_out = [d for d in dishes_out if d.is_allowed]
    dishes_out.sort(key=lambda d: (not d.is_allowed, -d.rating, d.price))
    return MenuOut(
        restaurant=_restaurant_to_out(user, restaurant, dishes_out),
        dishes=dishes_out,
        count=len(dishes_out),
    )


# --- Cart ---


def _get_or_create_cart(db: Session, user: User) -> Cart:
    stmt = (
        select(Cart)
        .options(selectinload(Cart.items).selectinload(CartItem.dish))
        .where(Cart.user_id == user.id)
        .execution_options(populate_existing=True)
    )
    cart = db.scalar(stmt)
    if cart is None:
        cart = Cart(user_id=user.id, restaurant_id=None)
        db.add(cart)
        db.flush()
        db.refresh(cart)
    return cart


def _build_cart_out(db: Session, user: User, cart: Cart) -> CartOut:
    if not cart.items:
        return CartOut()

    restaurant = db.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
    items_out: list[CartItemOut] = []
    total = 0.0
    max_prep = 0
    item_count = 0

    for ci in sorted(cart.items, key=lambda x: x.dish_id):
        dish = ci.dish
        line_total = round(float(dish.price) * ci.quantity, 2)
        total += line_total
        item_count += ci.quantity
        max_prep = max(max_prep, dish.prep_minutes)
        items_out.append(
            CartItemOut(
                dish_id=dish.id,
                dish_name=dish.name,
                veg_type=dish.veg_type,
                jain_friendly=dish.jain_friendly,
                spice_level=dish.spice_level,
                allergens=list(dish.allergens or []),
                quantity=ci.quantity,
                unit_price=float(dish.price),
                line_total=line_total,
                prep_minutes=dish.prep_minutes,
            )
        )

    total = round(total, 2)
    eta = compute_eta_minutes(user, restaurant, max_prep) if restaurant else None
    warnings: list[str] = []
    if user.budget is not None and total > float(user.budget):
        warnings.append(
            f"Cart total ₹{total:.0f} exceeds your profile budget of ₹{float(user.budget):.0f} (warning only)."
        )
    if total > config.HIGH_VALUE_THRESHOLD:
        warnings.append(
            f"Order total ₹{total:.0f} is above ₹{config.HIGH_VALUE_THRESHOLD:.0f}; extra reconfirmation is required."
        )

    return CartOut(
        restaurant_id=restaurant.id if restaurant else None,
        restaurant_name=restaurant.name if restaurant else None,
        restaurant_is_open=restaurant.is_open if restaurant else None,
        items=items_out,
        item_count=item_count,
        total_amount=total,
        eta_minutes=eta,
        warnings=warnings,
    )


def view_cart(db: Session, user: User) -> CartOut:
    cart = _get_or_create_cart(db, user)
    return _build_cart_out(db, user, cart)


def add_to_cart(db: Session, user: User, dish_id: str, quantity: int) -> CartOut:
    """Set exact quantity for a dish in the user's cart; 0 removes the item."""
    if quantity < 0:
        raise ServiceError("INVALID_QUANTITY", "Quantity must be 0 or a positive integer.")

    norm_dish_id = dish_id.strip().upper()
    cart = _get_or_create_cart(db, user)

    if quantity == 0:
        existing = next((ci for ci in cart.items if ci.dish_id == norm_dish_id), None)
        if existing is not None:
            cart.items.remove(existing)
            db.delete(existing)
            if not cart.items:
                cart.restaurant_id = None
            cart.updated_at = utcnow()
            db.commit()
        return view_cart(db, user)

    dish = db.get(Dish, norm_dish_id)
    if dish is None:
        raise ServiceError("DISH_NOT_FOUND", f"Dish '{dish_id}' not found.", status_code=404)

    restaurant = db.get(Restaurant, dish.restaurant_id)
    if restaurant is None:
        raise ServiceError("RESTAURANT_NOT_FOUND", "Restaurant for this dish was not found.", status_code=404)

    check_restaurant_open(restaurant)

    block_reason = check_dish_allowed_for_user(user, dish)
    if block_reason is not None:
        raise ServiceError(
            "DIETARY_OR_ALLERGEN_BLOCK",
            f"Cannot add '{dish.name}' ({dish.id}): {block_reason}",
            status_code=400,
        )

    if cart.items and cart.restaurant_id and cart.restaurant_id != dish.restaurant_id:
        current_rest = db.get(Restaurant, cart.restaurant_id)
        current_name = current_rest.name if current_rest else cart.restaurant_id
        raise ServiceError(
            "DIFFERENT_RESTAURANT",
            f"Your cart already has items from '{current_name}' ({cart.restaurant_id}). "
            "One restaurant per cart: remove existing items (set quantity to 0) before adding from another restaurant.",
            status_code=409,
        )

    cart.restaurant_id = dish.restaurant_id
    existing = next((ci for ci in cart.items if ci.dish_id == dish.id), None)
    if existing is None:
        db.add(CartItem(cart_id=cart.id, dish_id=dish.id, quantity=int(quantity)))
    else:
        existing.quantity = int(quantity)
    cart.updated_at = utcnow()
    db.commit()
    return view_cart(db, user)


def clear_cart(db: Session, user: User) -> CartOut:
    cart = _get_or_create_cart(db, user)
    for ci in list(cart.items):
        cart.items.remove(ci)
        db.delete(ci)
    cart.restaurant_id = None
    cart.updated_at = utcnow()
    db.commit()
    return view_cart(db, user)


# --- Orders ---


def _validate_cart_for_checkout(
    db: Session,
    user: User,
    cart: Cart,
    *,
    max_total: Optional[float] = None,
) -> tuple[Restaurant, CartOut, str]:
    if not cart.items or not cart.restaurant_id:
        raise ServiceError("EMPTY_CART", "Your cart is empty.")

    restaurant = db.get(Restaurant, cart.restaurant_id)
    if restaurant is None:
        raise ServiceError("RESTAURANT_NOT_FOUND", "Restaurant for this cart was not found.", status_code=404)

    check_restaurant_open(restaurant)

    for ci in cart.items:
        reason = check_dish_allowed_for_user(user, ci.dish)
        if reason is not None:
            raise ServiceError(
                "DIETARY_OR_ALLERGEN_BLOCK",
                f"Cannot proceed with '{ci.dish.name}' ({ci.dish.id}): {reason}",
                status_code=400,
            )

    cart_out = _build_cart_out(db, user, cart)
    if max_total is not None and cart_out.total_amount > float(max_total):
        raise ServiceError(
            "PRICE_CAP_EXCEEDED",
            f"Cart total ₹{cart_out.total_amount:.0f} exceeds your stated price limit of ₹{float(max_total):.0f}.",
            status_code=400,
        )

    cart_hash = compute_cart_hash(restaurant.id, cart.items)
    return restaurant, cart_out, cart_hash


def preview_order(
    db: Session,
    user: User,
    *,
    confirm_high_value: bool = False,
    max_total: Optional[float] = None,
) -> PreviewOrderOut:
    cart = _get_or_create_cart(db, user)
    restaurant, cart_out, cart_hash = _validate_cart_for_checkout(db, user, cart, max_total=max_total)
    eta = cart_out.eta_minutes or 0

    if cart_out.total_amount > config.HIGH_VALUE_THRESHOLD and not confirm_high_value:
        return PreviewOrderOut(
            status="needs_high_value_confirmation",
            confirmation_id=None,
            expires_at=None,
            confirm_ttl_seconds=config.CONFIRM_TTL_SECONDS,
            restaurant_id=restaurant.id,
            restaurant_name=restaurant.name,
            delivery_address=user.address,
            items=cart_out.items,
            total_amount=cart_out.total_amount,
            eta_minutes=eta,
            diet_checked=user.diet,
            allergens_checked=list(user.allergens or []),
            safety_check_passed=True,
            is_high_value=True,
            high_value_threshold=config.HIGH_VALUE_THRESHOLD,
            warnings=cart_out.warnings,
            message=(
                f"This order totals ₹{cart_out.total_amount:.0f}, which is above ₹{config.HIGH_VALUE_THRESHOLD:.0f}. "
                "Please confirm that you want to place this high-value order, then call preview_order with confirm_high_value=true."
            ),
        )

    now = utcnow()
    expires_at = now + timedelta(seconds=config.CONFIRM_TTL_SECONDS)
    conf_id = f"cfm_{secrets.token_urlsafe(16)}"
    db.add(
        OrderConfirmation(
            id=conf_id,
            user_id=user.id,
            restaurant_id=restaurant.id,
            cart_hash=cart_hash,
            total_amount=cart_out.total_amount,
            high_value_confirmed=bool(confirm_high_value or cart_out.total_amount > config.HIGH_VALUE_THRESHOLD),
            created_at=now,
            expires_at=expires_at,
        )
    )
    db.commit()

    return PreviewOrderOut(
        status="ready",
        confirmation_id=conf_id,
        expires_at=expires_at,
        confirm_ttl_seconds=config.CONFIRM_TTL_SECONDS,
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        delivery_address=user.address,
        items=cart_out.items,
        total_amount=cart_out.total_amount,
        eta_minutes=eta,
        diet_checked=user.diet,
        allergens_checked=list(user.allergens or []),
        safety_check_passed=True,
        is_high_value=cart_out.total_amount > config.HIGH_VALUE_THRESHOLD,
        high_value_threshold=config.HIGH_VALUE_THRESHOLD,
        warnings=cart_out.warnings,
        message=f"Order preview ready (total ₹{cart_out.total_amount:.0f}, ETA {eta} min). Confirmation valid for {config.CONFIRM_TTL_SECONDS // 60} minutes.",
    )


def place_order(db: Session, user: User, confirmation_id: str) -> OrderOut:
    if not confirmation_id or not confirmation_id.strip():
        raise ServiceError("CONFIRMATION_REQUIRED", "A valid confirmation_id from preview_order is required.")

    conf = db.scalar(
        select(OrderConfirmation).where(
            OrderConfirmation.id == confirmation_id.strip(),
            OrderConfirmation.user_id == user.id,
        )
    )
    if conf is None:
        raise ServiceError("INVALID_CONFIRMATION", "Confirmation ID is invalid or does not belong to this user.", status_code=400)

    if conf.used_at is not None:
        raise ServiceError("CONFIRMATION_USED", "This confirmation ID has already been used.", status_code=409)

    now = utcnow()
    if conf.expires_at < now:
        raise ServiceError("CONFIRMATION_EXPIRED", "This confirmation ID has expired. Please preview the order again.", status_code=400)

    cart = _get_or_create_cart(db, user)
    restaurant, cart_out, cart_hash = _validate_cart_for_checkout(db, user, cart)

    if conf.restaurant_id != restaurant.id or conf.cart_hash != cart_hash:
        raise ServiceError("CART_CHANGED", "Your cart changed since preview. Please preview the order again.", status_code=409)

    if cart_out.total_amount > config.HIGH_VALUE_THRESHOLD and not conf.high_value_confirmed:
        raise ServiceError(
            "HIGH_VALUE_RECONFIRM_REQUIRED",
            f"Orders above ₹{config.HIGH_VALUE_THRESHOLD:.0f} require explicit high-value reconfirmation.",
            status_code=400,
        )

    order_id = f"ORD-{secrets.token_hex(4).upper()}"
    order = Order(
        id=order_id,
        user_id=user.id,
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        delivery_address=user.address,
        city=user.city,
        total_amount=cart_out.total_amount,
        eta_minutes=cart_out.eta_minutes or 0,
        confirmation_id=conf.id,
        placed_at=now,
    )
    db.add(order)
    db.flush()

    for ci in cart.items:
        dish = ci.dish
        db.add(
            OrderItem(
                order_id=order.id,
                dish_id=dish.id,
                dish_name=dish.name,
                quantity=ci.quantity,
                unit_price=float(dish.price),
                line_total=round(float(dish.price) * ci.quantity, 2),
                veg_type=dish.veg_type,
                jain_friendly=dish.jain_friendly,
                allergens=list(dish.allergens or []),
            )
        )

    # Single-use confirmation consumed atomically with order creation
    conf.used_at = now
    for ci in list(cart.items):
        cart.items.remove(ci)
        db.delete(ci)
    cart.restaurant_id = None
    cart.updated_at = now
    db.commit()

    return track_order(db, user, order.id)


def compute_order_status(order: Order, now: datetime | None = None) -> str:
    if order.cancelled_at is not None:
        return "CANCELLED"
    elapsed = ((now or utcnow()) - order.placed_at).total_seconds()
    if elapsed >= config.STATUS_DELIVERED_AFTER_SECONDS:
        return "DELIVERED"
    if elapsed >= config.STATUS_OUT_FOR_DELIVERY_AFTER_SECONDS:
        return "OUT_FOR_DELIVERY"
    if elapsed >= config.STATUS_PREPARING_AFTER_SECONDS:
        return "PREPARING"
    if elapsed >= config.STATUS_ACCEPTED_AFTER_SECONDS:
        return "ACCEPTED"
    return "PLACED"


def build_order_timeline(order: Order, now: datetime | None = None) -> tuple[list[OrderTimelineStepOut], int]:
    """Compute step timestamps and remaining ETA seconds for the tracking timeline."""
    ref = now or utcnow()
    steps_def = [
        ("PLACED", "Order Placed", 0),
        ("ACCEPTED", "Restaurant Accepted", config.STATUS_ACCEPTED_AFTER_SECONDS),
        ("PREPARING", "Preparing Food", config.STATUS_PREPARING_AFTER_SECONDS),
        ("OUT_FOR_DELIVERY", "Out for Delivery", config.STATUS_OUT_FOR_DELIVERY_AFTER_SECONDS),
        ("DELIVERED", "Delivered", config.STATUS_DELIVERED_AFTER_SECONDS),
    ]
    elapsed = (ref - order.placed_at).total_seconds()
    timeline: list[OrderTimelineStepOut] = []
    if order.cancelled_at is not None:
        for code, label, offset in steps_def:
            step_at = order.placed_at + timedelta(seconds=offset)
            reached = step_at <= order.cancelled_at
            timeline.append(OrderTimelineStepOut(status=code, label=label, at=step_at, reached=reached))
        timeline.append(
            OrderTimelineStepOut(status="CANCELLED", label="Cancelled", at=order.cancelled_at, reached=True)
        )
        return timeline, 0

    for code, label, offset in steps_def:
        step_at = order.placed_at + timedelta(seconds=offset)
        timeline.append(
            OrderTimelineStepOut(status=code, label=label, at=step_at, reached=elapsed >= offset)
        )
    remaining = max(0, int(round(config.STATUS_DELIVERED_AFTER_SECONDS - elapsed)))
    return timeline, remaining


def _order_to_out(order: Order, now: datetime | None = None) -> OrderOut:
    ref = now or utcnow()
    status = compute_order_status(order, ref)
    timeline, eta_remaining = build_order_timeline(order, ref)
    return OrderOut(
        id=order.id,
        restaurant_id=order.restaurant_id,
        restaurant_name=order.restaurant_name,
        delivery_address=order.delivery_address,
        city=order.city,
        status=status,
        total_amount=float(order.total_amount),
        eta_minutes=order.eta_minutes,
        eta_remaining_seconds=eta_remaining,
        placed_at=order.placed_at,
        cancelled_at=order.cancelled_at,
        cancel_reason=order.cancel_reason,
        can_cancel=status in CANCELLABLE_STATUSES,
        timeline=timeline,
        items=[
            OrderItemOut(
                dish_id=item.dish_id,
                dish_name=item.dish_name,
                quantity=item.quantity,
                unit_price=float(item.unit_price),
                line_total=float(item.line_total),
                veg_type=item.veg_type,
                jain_friendly=item.jain_friendly,
                allergens=list(item.allergens or []),
            )
            for item in order.items
        ],
    )


def list_orders(db: Session, user: User) -> list[OrderOut]:
    stmt = (
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.user_id == user.id)
        .order_by(Order.placed_at.desc())
    )
    orders = db.scalars(stmt).all()
    now = utcnow()
    return [_order_to_out(o, now) for o in orders]


def track_order(db: Session, user: User, order_id: str) -> OrderOut:
    stmt = (
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.id == order_id.strip().upper(), Order.user_id == user.id)
    )
    order = db.scalar(stmt)
    if order is None:
        raise ServiceError("ORDER_NOT_FOUND", f"Order '{order_id}' not found.", status_code=404)
    return _order_to_out(order)


def cancel_order(db: Session, user: User, order_id: str, reason: Optional[str] = None) -> CancelOrderOut:
    stmt = (
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.id == order_id.strip().upper(), Order.user_id == user.id)
    )
    order = db.scalar(stmt)
    if order is None:
        raise ServiceError("ORDER_NOT_FOUND", f"Order '{order_id}' not found.", status_code=404)

    now = utcnow()
    status = compute_order_status(order, now)
    if status == "CANCELLED":
        raise ServiceError("ALREADY_CANCELLED", f"Order '{order.id}' is already cancelled.", status_code=409)
    if status not in CANCELLABLE_STATUSES:
        raise ServiceError(
            "CANNOT_CANCEL",
            f"Order '{order.id}' is currently {status} and can only be cancelled in PLACED or ACCEPTED.",
            status_code=409,
        )

    order.cancelled_at = now
    order.cancel_reason = (reason or "Cancelled by user").strip()[:255]
    db.commit()
    return CancelOrderOut(
        order_id=order.id,
        status="CANCELLED",
        cancelled_at=now,
        message=f"Order '{order.id}' has been cancelled.",
    )


# --- "Your usual" from past orders (still enforcing all safety rules) ---


def get_usual_orders(db: Session, user: User, limit: int = 5) -> list[UsualItemOut]:
    stmt = (
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.user_id == user.id, Order.cancelled_at.is_(None))
        .order_by(Order.placed_at.desc())
    )
    orders = db.scalars(stmt).all()
    if not orders:
        return []

    stats: dict[str, dict] = {}
    for order in orders:
        for item in order.items:
            entry = stats.get(item.dish_id)
            if entry is None:
                stats[item.dish_id] = {
                    "count": 1,
                    "last_ordered_at": order.placed_at,
                    "restaurant_id": order.restaurant_id,
                    "restaurant_name": order.restaurant_name,
                    "dish_name": item.dish_name,
                }
            else:
                entry["count"] += 1
                if order.placed_at > entry["last_ordered_at"]:
                    entry["last_ordered_at"] = order.placed_at

    ranked = sorted(stats.items(), key=lambda kv: (-kv[1]["count"], -kv[1]["last_ordered_at"].timestamp()))
    out: list[UsualItemOut] = []
    for dish_id, info in ranked:
        dish = db.get(Dish, dish_id)
        if dish is None:
            continue
        rest = db.get(Restaurant, dish.restaurant_id)
        if rest is None:
            continue
        blocked_reason: Optional[str] = None
        if not rest.is_open:
            blocked_reason = f"Restaurant '{rest.name}' is currently closed."
        elif config.CHECK_OPEN_HOURS and not is_within_open_hours(rest.open_hours):
            blocked_reason = f"Restaurant '{rest.name}' is outside open hours ({rest.open_hours})."
        else:
            blocked_reason = check_dish_allowed_for_user(user, dish)
        out.append(
            UsualItemOut(
                dish_id=dish.id,
                dish_name=dish.name,
                restaurant_id=rest.id,
                restaurant_name=rest.name,
                price=float(dish.price),
                veg_type=dish.veg_type,
                jain_friendly=dish.jain_friendly,
                allergens=list(dish.allergens or []),
                order_count=info["count"],
                last_ordered_at=info["last_ordered_at"],
                is_allowed=blocked_reason is None,
                blocked_reason=blocked_reason,
            )
        )
        if len(out) >= limit:
            break
    return out


# --- Feedback (REST only; comments NEVER go into LLM prompt) ---


def _feedback_to_out(fb: Feedback) -> FeedbackOut:
    return FeedbackOut(
        id=fb.id,
        kind=fb.kind,
        target_id=fb.target_id,
        order_id=fb.order_id,
        vote=fb.vote,
        rating=fb.rating,
        comment=fb.comment,
        created_at=fb.created_at,
    )


def create_feedback(
    db: Session,
    user: User,
    *,
    kind: str,
    target_id: Optional[str] = None,
    order_id: Optional[str] = None,
    vote: Optional[str] = None,
    rating: Optional[int] = None,
    comment: Optional[str] = None,
) -> FeedbackOut:
    clean_comment = comment.strip()[:1000] if comment and comment.strip() else None

    if kind == "chat_reply":
        if vote not in {"up", "down"}:
            raise ServiceError("INVALID_FEEDBACK", "chat_reply feedback requires vote='up' or 'down'.")
        fb = Feedback(
            user_id=user.id,
            kind="chat_reply",
            target_id=(target_id or "").strip()[:100] or None,
            order_id=None,
            vote=vote,
            rating=None,
            comment=clean_comment,
        )
    elif kind == "order_rating":
        if not order_id:
            raise ServiceError("ORDER_REQUIRED", "order_rating feedback requires order_id.")
        if rating is None or not (1 <= int(rating) <= 5):
            raise ServiceError("INVALID_RATING", "order_rating feedback requires rating between 1 and 5.")
        order = db.scalar(
            select(Order).where(Order.id == order_id.strip().upper(), Order.user_id == user.id)
        )
        if order is None:
            raise ServiceError("ORDER_NOT_FOUND", f"Order '{order_id}' not found.", status_code=404)
        status = compute_order_status(order)
        if status != "DELIVERED":
            raise ServiceError(
                "ORDER_NOT_DELIVERED",
                f"Order '{order.id}' is currently {status}; ratings are only allowed for DELIVERED orders.",
                status_code=400,
            )
        existing = db.scalar(
            select(Feedback).where(
                Feedback.user_id == user.id,
                Feedback.kind == "order_rating",
                Feedback.order_id == order.id,
            )
        )
        if existing is not None:
            existing.rating = int(rating)
            existing.comment = clean_comment
            existing.created_at = utcnow()
            db.commit()
            db.refresh(existing)
            return _feedback_to_out(existing)
        fb = Feedback(
            user_id=user.id,
            kind="order_rating",
            target_id=order.id,
            order_id=order.id,
            vote=None,
            rating=int(rating),
            comment=clean_comment,
        )
    else:
        raise ServiceError("INVALID_FEEDBACK_KIND", f"Unknown feedback kind '{kind}'.")

    db.add(fb)
    db.commit()
    db.refresh(fb)
    return _feedback_to_out(fb)


def list_feedback(db: Session, user: User) -> list[FeedbackOut]:
    stmt = (
        select(Feedback)
        .where(Feedback.user_id == user.id)
        .order_by(Feedback.created_at.desc())
    )
    return [_feedback_to_out(fb) for fb in db.scalars(stmt).all()]


def summarize_feedback(db: Session) -> dict:
    rows = db.scalars(select(Feedback)).all()
    thumbs_up = sum(1 for r in rows if r.kind == "chat_reply" and r.vote == "up")
    thumbs_down = sum(1 for r in rows if r.kind == "chat_reply" and r.vote == "down")
    comments_count = sum(1 for r in rows if r.comment)
    ratings = [r.rating for r in rows if r.kind == "order_rating" and r.rating is not None]
    avg_rating = round(sum(ratings) / len(ratings), 2) if ratings else None
    return {
        "total_feedback": len(rows),
        "chat_reply_total": thumbs_up + thumbs_down,
        "thumbs_up": thumbs_up,
        "thumbs_down": thumbs_down,
        "order_ratings_count": len(ratings),
        "average_order_rating": avg_rating,
        "comments_count": comments_count,
    }
