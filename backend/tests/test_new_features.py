"""Tests for Supabase URL normalization, seed safety, usuals, feedback, rate limiting, and unknown eval keys."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import config, service
from app.db import Base, normalize_database_url, utcnow
from app.models import Dish, Order, Restaurant, User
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


def test_normalize_database_url_for_supabase():
    assert normalize_database_url("postgres://u:p@aws-0.pooler.supabase.com:5432/postgres").startswith(
        "postgresql+psycopg2://"
    )
    assert normalize_database_url("postgresql://u:p@host:5432/postgres").startswith(
        "postgresql+psycopg2://"
    )
    assert normalize_database_url("sqlite:///./twiggy.db") == "sqlite:///./twiggy.db"


def test_seed_idempotent_preserves_users_and_orders(db_session):
    dish = db_session.query(Dish).join(Restaurant).filter(Restaurant.is_open.is_(True), Dish.veg_type == "veg").first()
    user, _ = service.create_eval_user_and_token(db_session, diet="veg", city="Bengaluru")
    service.add_to_cart(db_session, user, dish.id, 1)
    prev = service.preview_order(db_session, user)
    order = service.place_order(db_session, user, prev.confirmation_id)

    # Running seed again must NEVER wipe users or orders
    seed_database(db_session)
    assert db_session.get(User, user.id) is not None
    assert db_session.get(Order, order.id) is not None
    assert db_session.query(Restaurant).count() == 120
    assert db_session.query(Dish).count() == 3000


def test_usual_orders_respect_current_rules(db_session):
    dish = (
        db_session.query(Dish)
        .join(Restaurant)
        .filter(Restaurant.is_open.is_(True), Dish.veg_type == "veg")
        .all()
    )
    peanut_dish = next(d for d in dish if "peanut" in (d.allergens or []))
    user, _ = service.create_eval_user_and_token(db_session, diet="veg", allergens=[], city="Bengaluru")
    service.add_to_cart(db_session, user, peanut_dish.id, 1)
    prev = service.preview_order(db_session, user)
    service.place_order(db_session, user, prev.confirmation_id)

    usual_before = service.get_usual_orders(db_session, user)
    assert len(usual_before) == 1 and usual_before[0].is_allowed is True

    # Adding peanut allergy marks the usual item as blocked
    service.add_user_restrictions(db_session, user, allergens=["peanut"])
    usual_after = service.get_usual_orders(db_session, user)
    assert usual_after[0].is_allowed is False
    assert "peanut" in usual_after[0].blocked_reason.lower()


def test_feedback_rules_isolation_and_summary(db_session):
    dish = db_session.query(Dish).join(Restaurant).filter(Restaurant.is_open.is_(True), Dish.veg_type == "veg").first()
    alice, _ = service.create_eval_user_and_token(db_session, diet="nonveg", city="Bengaluru")
    bob, _ = service.create_eval_user_and_token(db_session, diet="nonveg", city="Bengaluru")

    fb_reply = service.create_feedback(db_session, alice, kind="chat_reply", target_id="msg_1", vote="up", comment="Fast!")
    assert fb_reply.vote == "up"

    # Place order for Alice
    service.add_to_cart(db_session, alice, dish.id, 1)
    prev = service.preview_order(db_session, alice)
    order = service.place_order(db_session, alice, prev.confirmation_id)

    # Cannot rate before DELIVERED
    with pytest.raises(service.ServiceError) as exc_early:
        service.create_feedback(db_session, alice, kind="order_rating", order_id=order.id, rating=5)
    assert exc_early.value.code == "ORDER_NOT_DELIVERED"

    # Advance to DELIVERED
    db_order = db_session.get(Order, order.id)
    db_order.placed_at = utcnow() - timedelta(seconds=config.STATUS_DELIVERED_AFTER_SECONDS + 5)
    db_session.commit()

    # Bob cannot rate Alice's order
    with pytest.raises(service.ServiceError) as exc_bob:
        service.create_feedback(db_session, bob, kind="order_rating", order_id=order.id, rating=1)
    assert exc_bob.value.code == "ORDER_NOT_FOUND"

    # Alice rates 4 stars
    fb_order = service.create_feedback(db_session, alice, kind="order_rating", order_id=order.id, rating=4, comment="Tasty")
    assert fb_order.rating == 4

    # Isolation: Bob sees zero feedback
    assert service.list_feedback(db_session, bob) == []
    assert len(service.list_feedback(db_session, alice)) == 2

    summary = service.summarize_feedback(db_session)
    assert summary["thumbs_up"] == 1
    assert summary["order_ratings_count"] == 1
    assert summary["average_order_rating"] == 4.0


def test_eval_token_rate_limit_allows_50_then_blocks(monkeypatch):
    from app import main as app_main

    app_main._eval_token_hits.clear()
    monkeypatch.setattr(config, "EVAL_TOKEN_RATE_LIMIT", 52)
    monkeypatch.setattr(config, "EVAL_TOKEN_WINDOW_SECONDS", 60)
    # DB is initialized & seeded by tests/conftest.py; avoid re-entering MCP lifespan.
    client = TestClient(app_main.app)
    for _ in range(52):
        r = client.post("/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Bengaluru"})
        assert r.status_code == 200
    r_blocked = client.post("/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Bengaluru"})
    assert r_blocked.status_code == 429
    app_main._eval_token_hits.clear()


def test_evals_unknown_expect_key_fails():
    from evals.run import _validate_expect_keys

    with pytest.raises(ValueError, match="Unknown expect key"):
        _validate_expect_keys([{"id": 99, "expect": {"bogus_key": True}}])
