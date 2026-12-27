"""FastAPI application serving REST endpoints, MCP Streamable HTTP at /mcp, and the web UI."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import config, genie, service
from app.config import CORS_ORIGINS
from app.db import SessionLocal, get_db, init_db
from app.mcp_server import build_mcp_app, mcp
from app.models import Restaurant, User
from app.schemas import (
    AuthOut,
    CancelOrderOut,
    CartOut,
    DietType,
    EvalTokenIn,
    EvalTokenOut,
    FeedbackIn,
    FeedbackOut,
    LocationSetIn,
    LocationUpdateOut,
    LoginIn,
    MenuOut,
    OrderOut,
    PreviewOrderOut,
    ProfileUpdateIn,
    SearchRestaurantsOut,
    SignupIn,
    UserProfileOut,
    UsualItemOut,
)
from app.seed import seed_database

# UI lives in frontend/ at the repo root. When this API is deployed alone, that directory is absent.
_BACKEND_DIR = Path(__file__).resolve().parents[1]
_REPO_ROOT = _BACKEND_DIR.parent
FRONTEND_DIR = _REPO_ROOT / "frontend"
if not (FRONTEND_DIR / "index.html").exists():
    FRONTEND_DIR = _BACKEND_DIR / "frontend"

# Simple in-memory per-IP sliding window limiter for /api/eval/token
_eval_token_hits: dict[str, deque[float]] = defaultdict(deque)


def _check_eval_rate_limit(request: Request) -> None:
    forwarded = request.headers.get("x-forwarded-for", "")
    client_ip = forwarded.split(",")[0].strip() if forwarded else (
        request.client.host if request.client else "unknown"
    )
    now = time.monotonic()
    window = config.EVAL_TOKEN_WINDOW_SECONDS
    limit = config.EVAL_TOKEN_RATE_LIMIT
    bucket = _eval_token_hits[client_ip]
    while bucket and (now - bucket[0]) > window:
        bucket.popleft()
    if len(bucket) >= limit:
        raise HTTPException(
            status_code=429,
            detail=f"Rate limit exceeded for /api/eval/token ({limit} per {window}s). Please wait and retry.",
        )
    bucket.append(now)


logger = logging.getLogger("twiggy")


@asynccontextmanager
async def lifespan(app: FastAPI):  # noqa: ARG001
    init_db()
    if config.AUTO_SEED_CATALOG:
        with SessionLocal() as db:
            # Seeds catalog only (restaurants & dishes); never creates test users or fake orders.
            if db.query(Restaurant).count() == 0:
                seed_database(db)
    db_kind = "sqlite" if config.DATABASE_URL.startswith("sqlite") else "postgres"
    logger.info(
        "Starting Twiggy Genie (env=%s, db=%s, llm_model=%s, cors_origins=%s)",
        config.ENVIRONMENT,
        db_kind,
        config.LLM_MODEL,
        CORS_ORIGINS,
    )
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="Twiggy Genie", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS or ["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(service.ServiceError)
async def service_error_handler(request, exc: service.ServiceError):  # noqa: ARG001
    return JSONResponse(status_code=exc.status_code, content={"error": exc.code, "message": exc.message})


def get_bearer_token(authorization: Optional[str] = Header(default=None)) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization Bearer header.")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Empty bearer token.")
    return token


def get_current_user(
    token: str = Depends(get_bearer_token),
    db: Session = Depends(get_db),
) -> User:
    user = service.authenticate_token(db, token)
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid or revoked bearer token.")
    return user


# --- Health ---


@app.get("/health")
def health():
    db_kind = "sqlite" if config.DATABASE_URL.startswith("sqlite") else "postgres"
    return {
        "status": "ok",
        "service": "twiggy-genie",
        "environment": config.ENVIRONMENT,
        "database": db_kind,
    }


# --- Auth & Profile ---


@app.post("/api/auth/signup", response_model=AuthOut, status_code=201)
def signup(payload: SignupIn, db: Session = Depends(get_db)):
    user, token = service.signup_user(
        db,
        email=payload.email,
        password=payload.password,
        name=payload.name,
        address=payload.address,
        city=payload.city,
        lat=payload.lat,
        lng=payload.lng,
        diet=payload.diet,
        allergens=payload.allergens,
        budget=payload.budget,
    )
    return AuthOut(token=token, user=service.user_to_out(user))


@app.post("/api/auth/login", response_model=AuthOut)
def login(payload: LoginIn, db: Session = Depends(get_db)):
    user, token = service.login_user(db, email=payload.email, password=payload.password)
    return AuthOut(token=token, user=service.user_to_out(user))


@app.get("/api/profile", response_model=UserProfileOut)
def get_profile(user: User = Depends(get_current_user)):
    return service.user_to_out(user)


def _reset_chat_confirmation(user_id: int) -> None:
    st = _chat_states.get(user_id)
    if st is not None:
        st.last_preview_confirmation_id = None
        st.user_confirmed_preview = False
        st.saw_high_value_prompt = False
        st.high_value_reconfirmed = False


@app.put("/api/profile", response_model=UserProfileOut)
def update_profile_route(
    payload: ProfileUpdateIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    old_city = user.city
    old_coords = service.round_coords(user.lat, user.lng)
    updated = service.update_profile(
        db,
        user,
        name=payload.name,
        address=payload.address,
        city=payload.city,
        lat=payload.lat,
        lng=payload.lng,
        diet=payload.diet,
        allergens=payload.allergens,
        budget=payload.budget,
    )
    if updated.city != old_city or service.round_coords(updated.lat, updated.lng) != old_coords:
        _reset_chat_confirmation(user.id)
    return service.user_to_out(updated)


@app.post("/api/profile/location", response_model=LocationUpdateOut)
def set_location_route(
    payload: LocationSetIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """REST-only endpoint for the logged-in user to set optional rounded coordinates for ETA."""
    res = service.set_user_location(
        db,
        user,
        lat=payload.lat,
        lng=payload.lng,
        confirm_city_switch=payload.confirm_city_switch,
    )
    if res.changed:
        _reset_chat_confirmation(user.id)
    return res


@app.delete("/api/profile/location", response_model=LocationUpdateOut)
def clear_location_route(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """REST-only endpoint to remove custom coordinates and revert to the city centre default."""
    res = service.clear_user_location(db, user)
    _reset_chat_confirmation(user.id)
    return res


@app.post("/api/eval/token", response_model=EvalTokenOut)
def eval_token(payload: EvalTokenIn, request: Request, db: Session = Depends(get_db)):
    _check_eval_rate_limit(request)
    _, token = service.create_eval_user_and_token(
        db,
        diet=payload.diet,
        allergens=payload.allergens,
        city=payload.city,
        budget=payload.budget,
    )
    return EvalTokenOut(token=token)


# --- Catalog ---


@app.get("/api/restaurants", response_model=SearchRestaurantsOut)
def search_restaurants_route(
    city: Optional[str] = None,
    cuisine: Optional[str] = None,
    veg: Optional[DietType] = None,
    max_price: Optional[float] = None,
    min_rating: Optional[float] = None,
    max_eta: Optional[int] = None,
    min_spice: Optional[int] = None,
    max_spice: Optional[int] = None,
    query: Optional[str] = None,
    limit: int = Query(default=12, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.search_restaurants(
        db,
        user,
        city=city,
        cuisine=cuisine,
        veg=veg,
        max_price=max_price,
        min_rating=min_rating,
        max_eta=max_eta,
        min_spice=min_spice,
        max_spice=max_spice,
        query=query,
        limit=limit,
    )


@app.get("/api/restaurants/{restaurant_id}/menu", response_model=MenuOut)
def get_menu_route(
    restaurant_id: str,
    only_allowed: bool = False,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.get_menu(db, user, restaurant_id, only_allowed=only_allowed)


# --- Cart ---


class AddToCartIn(BaseModel):
    dish_id: str
    quantity: int = Field(..., ge=0)


@app.get("/api/cart", response_model=CartOut)
def view_cart_route(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return service.view_cart(db, user)


@app.post("/api/cart", response_model=CartOut)
def add_to_cart_route(
    payload: AddToCartIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.add_to_cart(db, user, payload.dish_id, payload.quantity)


# --- Orders & SSE tracking timeline ---


class PreviewOrderIn(BaseModel):
    confirm_high_value: bool = False
    max_total: Optional[float] = None


class PlaceOrderIn(BaseModel):
    confirmation_id: str


class CancelOrderIn(BaseModel):
    reason: Optional[str] = None


@app.post("/api/orders/preview", response_model=PreviewOrderOut)
def preview_order_route(
    payload: PreviewOrderIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.preview_order(
        db,
        user,
        confirm_high_value=payload.confirm_high_value,
        max_total=payload.max_total,
    )


@app.post("/api/orders", response_model=OrderOut, status_code=201)
def place_order_route(
    payload: PlaceOrderIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.place_order(db, user, payload.confirmation_id)


@app.get("/api/orders", response_model=list[OrderOut])
def list_orders_route(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return service.list_orders(db, user)


@app.get("/api/orders/usual", response_model=list[UsualItemOut])
def usual_orders_route(
    limit: int = Query(default=5, ge=1, le=20),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.get_usual_orders(db, user, limit=limit)


@app.get("/api/orders/{order_id}", response_model=OrderOut)
def track_order_route(
    order_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.track_order(db, user, order_id)


@app.get("/api/orders/{order_id}/stream")
async def stream_order_status(
    order_id: str,
    request: Request,
    user: User = Depends(get_current_user),
):
    """SSE stream emitting live order status, timeline step times, and ETA countdown."""
    # Verify ownership before starting SSE stream
    with SessionLocal() as db:
        service.track_order(db, user, order_id)

    async def event_stream():
        yield "retry: 3000\n\n"
        while True:
            if await request.is_disconnected():
                break
            with SessionLocal() as db:
                try:
                    order_out = service.track_order(db, user, order_id)
                except service.ServiceError:
                    yield f"event: error\ndata: {json.dumps({'message': 'Order not found'})}\n\n"
                    break
            yield f"event: status\ndata: {order_out.model_dump_json()}\n\n"
            if order_out.status in {"DELIVERED", "CANCELLED"}:
                break
            await asyncio.sleep(2)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/orders/{order_id}/cancel", response_model=CancelOrderOut)
def cancel_order_route(
    order_id: str,
    payload: CancelOrderIn | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.cancel_order(db, user, order_id, reason=payload.reason if payload else None)


# --- Feedback (REST only; comments NEVER go into LLM prompt) ---


@app.post("/api/feedback", response_model=FeedbackOut, status_code=201)
def create_feedback_route(
    payload: FeedbackIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.create_feedback(
        db,
        user,
        kind=payload.kind,
        target_id=payload.target_id,
        order_id=payload.order_id,
        vote=payload.vote,
        rating=payload.rating,
        comment=payload.comment,
    )


@app.get("/api/feedback", response_model=list[FeedbackOut])
def list_feedback_route(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return service.list_feedback(db, user)


# --- Genie Chat (SSE streaming) ---

_chat_states: dict[int, genie.ConversationState] = {}


class ChatIn(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)


@app.post("/api/chat/reset")
def reset_chat(user: User = Depends(get_current_user)):
    _chat_states.pop(user.id, None)
    return {"ok": True}


@app.post("/api/chat")
async def chat_route(
    payload: ChatIn,
    request: Request,
    token: str = Depends(get_bearer_token),
    user: User = Depends(get_current_user),
):
    state = _chat_states.setdefault(user.id, genie.ConversationState())
    # Prefer explicit MCP_SERVER_URL when configured; else derive from request host/port.
    base = str(request.base_url).rstrip("/")
    mcp_url = config.MCP_SERVER_URL or f"{base}/mcp"
    cancel_event = asyncio.Event()

    async def event_stream():
        try:
            async for evt in genie.run_genie_turn(
                user_token=token,
                user_id=user.id,
                user_message=payload.message,
                state=state,
                mcp_url=mcp_url,
                cancel_event=cancel_event,
            ):
                if await request.is_disconnected():
                    cancel_event.set()
                    break
                name = evt["event"]
                data = json.dumps(evt["data"], default=str)
                yield f"event: {name}\ndata: {data}\n\n"
        except asyncio.CancelledError:
            cancel_event.set()
            raise

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --- Frontend ---


@app.get("/")
def serve_index():
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.exists():
        return {"message": "Twiggy Genie API running. UI is served from frontend/ when present."}
    return FileResponse(index_path)


@app.get("/config.js")
def serve_frontend_config():
    config_path = FRONTEND_DIR / "config.js"
    if not config_path.exists():
        return JSONResponse({"message": "frontend/config.js not found"}, status_code=404)
    return FileResponse(config_path, media_type="application/javascript")


# --- Mount MCP Streamable HTTP sub-app at root so its internal /mcp route is exposed at /mcp ---
app.mount("/", build_mcp_app())
