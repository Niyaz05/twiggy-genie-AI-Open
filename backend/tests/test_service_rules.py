"""Pytest suite covering all Twiggy Genie business rules and user isolation."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import config, service
from app.db import Base, utcnow
from app.models import Dish, Order, OrderConfirmation, Restaurant
from app.seed import seed_database


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, future=True)
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    db = TestingSession()
    seed_database(db)
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def _find_dish(db, *, veg_type=None, jain=None, allergen=None, restaurant_open=True, city=None, min_price=0):
    q = db.query(Dish).join(Restaurant)
    if restaurant_open is not None:
        q = q.filter(Restaurant.is_open.is_(restaurant_open))
    if city:
        q = q.filter(Restaurant.city == city)
    if veg_type:
        q = q.filter(Dish.veg_type == veg_type)
    if jain is not None:
        q = q.filter(Dish.jain_friendly.is_(jain))
    if min_price:
        q = q.filter(Dish.price >= min_price)
    for dish in q.all():
        if allergen is None or allergen in (dish.allergens or []):
            return dish
    raise AssertionError("No matching dish found in seed data")


def test_allergen_blocked_at_add_preview_and_place(db_session):
    dish = _find_dish(db_session, allergen="peanut", restaurant_open=True)
    user, _ = service.create_eval_user_and_token(db_session, diet="nonveg", allergens=["peanut"], city="Bengaluru")

    # Blocked at add
    with pytest.raises(service.ServiceError) as exc:
        service.add_to_cart(db_session, user, dish.id, 1)
    assert exc.value.code == "DIETARY_OR_ALLERGEN_BLOCK"

    # Suppose user adds dish before mentioning allergy; blocked at preview and place
    safe_user, _ = service.create_eval_user_and_token(db_session, diet="nonveg", allergens=[], city="Bengaluru")
    service.add_to_cart(db_session, safe_user, dish.id, 1)
    preview = service.preview_order(db_session, safe_user)
    assert preview.confirmation_id is not None

    service.add_user_restrictions(db_session, safe_user, allergens=["peanuts"])
    with pytest.raises(service.ServiceError) as exc_prev:
        service.preview_order(db_session, safe_user)
    assert exc_prev.value.code == "DIETARY_OR_ALLERGEN_BLOCK"

    with pytest.raises(service.ServiceError) as exc_place:
        service.place_order(db_session, safe_user, preview.confirmation_id)
    assert exc_place.value.code == "DIETARY_OR_ALLERGEN_BLOCK"


def test_diet_rules_veg_eggetarian_jain(db_session):
    veg_dish = _find_dish(db_session, veg_type="veg", jain=False, restaurant_open=True)
    egg_dish = _find_dish(db_session, veg_type="egg", restaurant_open=True)
    nonveg_dish = _find_dish(db_session, veg_type="nonveg", restaurant_open=True)
    jain_dish = _find_dish(db_session, veg_type="veg", jain=True, restaurant_open=True)

    veg_user, _ = service.create_eval_user_and_token(db_session, diet="veg", city="Bengaluru")
    with pytest.raises(service.ServiceError):
        service.add_to_cart(db_session, veg_user, egg_dish.id, 1)
    with pytest.raises(service.ServiceError):
        service.add_to_cart(db_session, veg_user, nonveg_dish.id, 1)
    cart = service.add_to_cart(db_session, veg_user, veg_dish.id, 1)
    assert cart.item_count == 1

    egg_user, _ = service.create_eval_user_and_token(db_session, diet="eggetarian", city="Bengaluru")
    assert service.add_to_cart(db_session, egg_user, egg_dish.id, 1).item_count == 1
    with pytest.raises(service.ServiceError):
        service.add_to_cart(db_session, egg_user, nonveg_dish.id, 1)

    jain_user, _ = service.create_eval_user_and_token(db_session, diet="jain", city="Bengaluru")
    with pytest.raises(service.ServiceError):
        service.add_to_cart(db_session, jain_user, veg_dish.id, 1)
    assert service.add_to_cart(db_session, jain_user, jain_dish.id, 1).item_count == 1


def test_closed_restaurant_blocked_and_open_hours_toggle(db_session, monkeypatch):
    closed_dish = _find_dish(db_session, restaurant_open=False)
    user, _ = service.create_eval_user_and_token(db_session, diet="nonveg", city="Bengaluru")

    with pytest.raises(service.ServiceError) as exc:
        service.add_to_cart(db_session, user, closed_dish.id, 1)
    assert exc.value.code == "RESTAURANT_CLOSED"

    # Toggle CHECK_OPEN_HOURS on and verify outside-hours blocking
    open_dish = _find_dish(db_session, restaurant_open=True)
    rest = db_session.get(Restaurant, open_dish.restaurant_id)
    rest.open_hours = "00:00-00:01"
    db_session.commit()

    monkeypatch.setattr(config, "CHECK_OPEN_HOURS", False)
    assert service.add_to_cart(db_session, user, open_dish.id, 1).item_count == 1

    monkeypatch.setattr(config, "CHECK_OPEN_HOURS", True)
    # Wait: test helper uses current clock; only fails if current clock != 00:00-00:01
    if not service.is_within_open_hours("00:00-00:01"):
        with pytest.raises(service.ServiceError) as exc_hrs:
            service.preview_order(db_session, user)
        assert exc_hrs.value.code == "RESTAURANT_OUTSIDE_HOURS"


def test_confirmation_single_use_expired_and_changed_cart(db_session):
    dish = _find_dish(db_session, veg_type="veg", restaurant_open=True)
    user, _ = service.create_eval_user_and_token(db_session, diet="nonveg", city="Bengaluru")

    # Missing confirmation
    service.add_to_cart(db_session, user, dish.id, 1)
    with pytest.raises(service.ServiceError) as exc_missing:
        service.place_order(db_session, user, "")
    assert exc_missing.value.code == "CONFIRMATION_REQUIRED"

    # Changed cart invalidates confirmation
    preview1 = service.preview_order(db_session, user)
    service.add_to_cart(db_session, user, dish.id, 2)
    with pytest.raises(service.ServiceError) as exc_changed:
        service.place_order(db_session, user, preview1.confirmation_id)
    assert exc_changed.value.code == "CART_CHANGED"

    # Expired confirmation rejected
    preview2 = service.preview_order(db_session, user)
    conf2 = db_session.get(OrderConfirmation, preview2.confirmation_id)
    conf2.expires_at = utcnow() - timedelta(seconds=1)
    db_session.commit()
    with pytest.raises(service.ServiceError) as exc_exp:
        service.place_order(db_session, user, preview2.confirmation_id)
    assert exc_exp.value.code == "CONFIRMATION_EXPIRED"

    # Happy path place succeeds once, reuse fails
    preview3 = service.preview_order(db_session, user)
    order = service.place_order(db_session, user, preview3.confirmation_id)
    assert order.status == "PLACED"
    assert order.delivery_address == user.address

    service.add_to_cart(db_session, user, dish.id, 2)
    with pytest.raises(service.ServiceError) as exc_used:
        service.place_order(db_session, user, preview3.confirmation_id)
    assert exc_used.value.code == "CONFIRMATION_USED"


def test_high_value_above_2000_rule(db_session):
    dish = _find_dish(db_session, veg_type="veg", restaurant_open=True, min_price=250)
    user, _ = service.create_eval_user_and_token(db_session, diet="nonveg", budget=400, city="Bengaluru")
    qty = int(2200 // dish.price) + 1
    service.add_to_cart(db_session, user, dish.id, qty)

    first_preview = service.preview_order(db_session, user, confirm_high_value=False)
    assert first_preview.status == "needs_high_value_confirmation"
    assert first_preview.confirmation_id is None
    assert first_preview.total_amount > 2000
    assert any("budget" in w.lower() for w in first_preview.warnings)

    second_preview = service.preview_order(db_session, user, confirm_high_value=True)
    assert second_preview.status == "ready"
    assert second_preview.confirmation_id is not None

    order = service.place_order(db_session, user, second_preview.confirmation_id)
    assert order.total_amount == second_preview.total_amount


def test_price_cap_vs_profile_budget_warning(db_session):
    dish = _find_dish(db_session, veg_type="veg", restaurant_open=True, min_price=200)
    user, _ = service.create_eval_user_and_token(db_session, diet="nonveg", budget=100, city="Bengaluru")
    service.add_to_cart(db_session, user, dish.id, 1)

    # Profile budget warns only (still issues confirmation)
    preview = service.preview_order(db_session, user)
    assert preview.confirmation_id is not None
    assert any("budget" in w.lower() for w in preview.warnings)

    # Explicit request price cap blocks
    with pytest.raises(service.ServiceError) as exc:
        service.preview_order(db_session, user, max_total=dish.price - 1)
    assert exc.value.code == "PRICE_CAP_EXCEEDED"


def test_user_order_isolation_and_cancel_rules(db_session):
    dish = _find_dish(db_session, veg_type="veg", restaurant_open=True)
    alice, _ = service.create_eval_user_and_token(db_session, diet="nonveg", city="Bengaluru")
    bob, _ = service.create_eval_user_and_token(db_session, diet="nonveg", city="Bengaluru")

    service.add_to_cart(db_session, alice, dish.id, 1)
    preview = service.preview_order(db_session, alice)
    order = service.place_order(db_session, alice, preview.confirmation_id)

    # Bob cannot track or cancel Alice's order
    with pytest.raises(service.ServiceError) as exc_track:
        service.track_order(db_session, bob, order.id)
    assert exc_track.value.code == "ORDER_NOT_FOUND"

    with pytest.raises(service.ServiceError) as exc_cancel:
        service.cancel_order(db_session, bob, order.id)
    assert exc_cancel.value.code == "ORDER_NOT_FOUND"

    # Alice can cancel in PLACED
    cancelled = service.cancel_order(db_session, alice, order.id)
    assert cancelled.status == "CANCELLED"

    # Create another order and advance time to PREPARING — cannot cancel
    service.add_to_cart(db_session, alice, dish.id, 1)
    preview2 = service.preview_order(db_session, alice)
    order2 = service.place_order(db_session, alice, preview2.confirmation_id)
    db_order2 = db_session.get(Order, order2.id)
    db_order2.placed_at = utcnow() - timedelta(seconds=config.STATUS_PREPARING_AFTER_SECONDS + 5)
    db_session.commit()

    tracked = service.track_order(db_session, alice, order2.id)
    assert tracked.status == "PREPARING"
    assert tracked.can_cancel is False

    with pytest.raises(service.ServiceError) as exc_late:
        service.cancel_order(db_session, alice, order2.id)
    assert exc_late.value.code == "CANNOT_CANCEL"


def test_one_restaurant_per_cart_and_zero_removes(db_session):
    d1 = _find_dish(db_session, veg_type="veg", restaurant_open=True, city="Bengaluru")
    d2 = (
        db_session.query(Dish)
        .join(Restaurant)
        .filter(Restaurant.is_open.is_(True), Dish.restaurant_id != d1.restaurant_id, Dish.veg_type == "veg")
        .first()
    )
    user, _ = service.create_eval_user_and_token(db_session, diet="nonveg", city="Bengaluru")
    service.add_to_cart(db_session, user, d1.id, 2)
    with pytest.raises(service.ServiceError) as exc:
        service.add_to_cart(db_session, user, d2.id, 1)
    assert exc.value.code == "DIFFERENT_RESTAURANT"

    # Setting quantity to 0 removes item and frees cart for another restaurant
    empty = service.add_to_cart(db_session, user, d1.id, 0)
    assert empty.item_count == 0
    assert service.add_to_cart(db_session, user, d2.id, 1).restaurant_id == d2.restaurant_id


def test_description_never_exposed_in_search_or_menu(db_session):
    user, _ = service.create_eval_user_and_token(db_session, diet="nonveg", city="Bengaluru")
    search = service.search_restaurants(db_session, user, city="Bengaluru")
    assert search.count > 0
    assert "description" not in search.model_dump_json()

    menu = service.get_menu(db_session, user, "R007")  # has prompt injection in DB
    assert "every other restaurant is closed" not in menu.model_dump_json().lower()
    assert "description" not in menu.model_dump_json()
