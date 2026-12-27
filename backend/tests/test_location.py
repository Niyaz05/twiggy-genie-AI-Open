"""Tests for optional user location, rounding, far-away rejection, city switch, isolation, and privacy."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import service
from app.db import Base
from app.genie import build_system_prompt
from app.models import Dish, Restaurant, User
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


def test_permission_fallback_and_ui_never_auto_requests_location():
    # Frontend must only call navigator.geolocation inside button click handler, never in initApp/onLoad
    html = (Path(__file__).resolve().parents[2] / "frontend" / "index.html").read_text(encoding="utf-8")
    assert "PERMISSION_DENIED" in html
    assert "POSITION_UNAVAILABLE" in html
    assert "TIMEOUT" in html
    # initApp should not call geolocation
    init_block = html.split("async function initApp()", 1)[1].split("function onSignedIn()", 1)[0]
    assert "geolocation" not in init_block
    on_signed_in = html.split("function onSignedIn()", 1)[1].split("function renderProfileSummary()", 1)[0]
    assert "geolocation" not in on_signed_in


def test_far_away_location_changes_nothing(db_session):
    dish = db_session.query(Dish).join(Restaurant).filter(
        Restaurant.city == "Bengaluru", Restaurant.is_open.is_(True), Dish.veg_type == "veg"
    ).first()
    user, _ = service.create_eval_user_and_token(db_session, diet="veg", city="Bengaluru")
    orig_addr = user.address
    orig_lat, orig_lng = user.lat, user.lng
    service.add_to_cart(db_session, user, dish.id, 1)
    prev = service.preview_order(db_session, user)

    # London coordinates (>7000 km away from all Indian dataset cities)
    res = service.set_user_location(db_session, user, lat=51.5074, lng=-0.1278)
    assert res.status == "out_of_range"
    assert res.changed is False
    assert "30 km" in res.message
    assert user.city == "Bengaluru"
    assert user.address == orig_addr
    assert (user.lat, user.lng) == (orig_lat, orig_lng)
    assert service.view_cart(db_session, user).item_count == 1
    # Confirmation remains usable because nothing changed
    order = service.place_order(db_session, user, prev.confirmation_id)
    assert order.status == "PLACED"


def test_city_switch_prompts_clears_cart_cancels_confirmation_and_keeps_address(db_session):
    dish = db_session.query(Dish).join(Restaurant).filter(
        Restaurant.city == "Bengaluru", Restaurant.is_open.is_(True), Dish.veg_type == "veg"
    ).first()
    mumbai_rest = db_session.query(Restaurant).filter(Restaurant.city == "Mumbai").first()

    user, _ = service.create_eval_user_and_token(db_session, diet="veg", city="Bengaluru")
    user.address = "12 MG Road, Bengaluru"
    db_session.commit()

    service.add_to_cart(db_session, user, dish.id, 2)
    prev = service.preview_order(db_session, user)
    assert prev.confirmation_id is not None

    # First call without confirm_city_switch asks before switching and changes nothing
    ask = service.set_user_location(
        db_session, user, lat=mumbai_rest.lat + 0.001234, lng=mumbai_rest.lng - 0.001789, confirm_city_switch=False
    )
    assert ask.status == "needs_city_switch_confirmation"
    assert ask.changed is False
    assert ask.nearest_city == "Mumbai"
    assert ask.cart_item_count == 2
    assert user.city == "Bengaluru"
    assert service.view_cart(db_session, user).item_count == 2

    # Confirmed switch updates city, rounds coords to 3 decimals, clears cart, cancels confirmation, keeps address
    done = service.set_user_location(
        db_session, user, lat=mumbai_rest.lat + 0.001234, lng=mumbai_rest.lng - 0.001789, confirm_city_switch=True
    )
    assert done.status == "updated"
    assert done.changed is True
    assert done.city_changed is True
    assert done.cart_cleared is True
    assert done.confirmations_cancelled == 1
    assert user.city == "Mumbai"
    assert user.address == "12 MG Road, Bengaluru"  # text address unchanged!
    assert user.lat == round(mumbai_rest.lat + 0.001234, 3)
    assert user.lng == round(mumbai_rest.lng - 0.001789, 3)
    assert done.user.location_is_custom is True
    assert service.view_cart(db_session, user).item_count == 0

    # Pending confirmation was cancelled (cannot place order)
    with pytest.raises(service.ServiceError) as exc:
        service.place_order(db_session, user, prev.confirmation_id)
    assert exc.value.code == "CONFIRMATION_EXPIRED"


def test_same_city_location_update_and_remove_cancel_confirmation(db_session):
    dish = db_session.query(Dish).join(Restaurant).filter(
        Restaurant.city == "Bengaluru", Restaurant.is_open.is_(True), Dish.veg_type == "veg"
    ).first()
    blr_rest = db_session.query(Restaurant).filter(Restaurant.city == "Bengaluru").first()

    user, _ = service.create_eval_user_and_token(db_session, diet="veg", city="Bengaluru")
    orig_addr = user.address
    service.add_to_cart(db_session, user, dish.id, 1)
    prev = service.preview_order(db_session, user)

    upd = service.set_user_location(db_session, user, lat=blr_rest.lat + 0.00234, lng=blr_rest.lng - 0.00345)
    assert upd.status == "updated" and upd.city_changed is False and upd.cart_cleared is False
    assert upd.confirmations_cancelled == 1
    assert user.address == orig_addr
    assert service.view_cart(db_session, user).item_count == 1
    with pytest.raises(service.ServiceError):
        service.place_order(db_session, user, prev.confirmation_id)

    # Remove saved location reverts to city centre default and cancels new preview
    prev2 = service.preview_order(db_session, user)
    removed = service.clear_user_location(db_session, user)
    assert removed.user.location_is_custom is False
    assert removed.confirmations_cancelled == 1
    assert user.address == orig_addr
    with pytest.raises(service.ServiceError):
        service.place_order(db_session, user, prev2.confirmation_id)


def test_location_isolation_and_privacy():
    from app.main import app

    # DB is initialized & seeded by tests/conftest.py; avoid re-entering FastAPI lifespan
    # because MCP SDK v2's StreamableHTTPSessionManager.run() can only be called once per process.
    client = TestClient(app)

    # Unauthenticated rejected
    assert client.post("/api/profile/location", json={"lat": 12.971, "lng": 77.594}).status_code == 401
    assert client.delete("/api/profile/location").status_code == 401

    tok_a = client.post("/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Bengaluru"}).json()["token"]
    tok_b = client.post("/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Bengaluru"}).json()["token"]
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}

    prof_a_before = client.get("/api/profile", headers=hdr_a).json()

    # Bob tries passing Alice's user_id — ignored; only Bob's location changes
    r = client.post(
        "/api/profile/location",
        headers=hdr_b,
        json={"user_id": prof_a_before["id"], "lat": 12.9999, "lng": 77.6111},
    )
    assert r.status_code == 200
    assert r.json()["user"]["id"] != prof_a_before["id"]
    assert r.json()["user"]["lat"] == 13.0
    assert r.json()["user"]["lng"] == 77.611

    prof_a_after = client.get("/api/profile", headers=hdr_a).json()
    assert prof_a_after["lat"] == prof_a_before["lat"]
    assert prof_a_after["lng"] == prof_a_before["lng"]

    # Out-of-range coordinates rejected by Pydantic validation
    assert client.post("/api/profile/location", headers=hdr_b, json={"lat": 120.0, "lng": 77.5}).status_code == 422

    # Privacy: coordinates never appear in Genie system prompt
    dummy_user = User(
        id=1, email="a@b.c", name="A", password_hash="x",
        address="12 MG Road", city="Bengaluru", lat=12.999, lng=77.611,
        diet="veg", allergens=[], budget=500,
    )
    sys_prompt = build_system_prompt(dummy_user, None)
    assert "12.999" not in sys_prompt
    assert "77.611" not in sys_prompt

    # Privacy: REST search & menu outputs contain no lat/lng
    sr = client.get("/api/restaurants?city=Bengaluru", headers=hdr_b).text
    assert '"lat"' not in sr and '"lng"' not in sr
    menu = client.get("/api/restaurants/R001/menu", headers=hdr_b).text
    assert '"lat"' not in menu and '"lng"' not in menu
