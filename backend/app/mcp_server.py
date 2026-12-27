"""Official MCP Python SDK (v2) server over Streamable HTTP at /mcp."""

from __future__ import annotations

from typing import Optional

from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from sqlalchemy.orm import Session

from app import config, service
from app.db import SessionLocal
from app.models import User
from app.schemas import (
    CancelOrderOut,
    CartOut,
    DietType,
    MenuOut,
    OrderOut,
    PreviewOrderOut,
    SearchRestaurantsOut,
)


class TwiggyTokenVerifier(TokenVerifier):
    """Verify opaque per-user bearer tokens against SHA-256 hashes in the DB."""

    async def verify_token(self, token: str) -> AccessToken | None:
        with SessionLocal() as db:
            user = service.authenticate_token(db, token)
            if user is None:
                return None
            return AccessToken(
                token=token,
                client_id=str(user.id),
                scopes=["twiggy"],
                subject=str(user.id),
            )


def _get_authenticated_user(db: Session) -> User:
    access = get_access_token()
    if access is None or not access.client_id:
        raise ToolError("Authentication required: provide a valid Bearer token.")
    try:
        user_id = int(access.client_id)
    except ValueError as exc:
        raise ToolError("Invalid access token subject.") from exc
    user = db.get(User, user_id)
    if user is None:
        raise ToolError("Authenticated user no longer exists.")
    return user


mcp = MCPServer(
    name="Twiggy Genie",
    instructions=(
        "Food ordering tools for Twiggy Genie. Every call is scoped to the authenticated user. "
        "Respect dietary restrictions, allergens, closed restaurants, price caps, and confirmation rules."
    ),
    token_verifier=TwiggyTokenVerifier(),
    auth=AuthSettings(
        issuer_url=AnyHttpUrl("http://127.0.0.1:8000"),
        resource_server_url=None,
        validate_token_resource=False,
    ),
)


@mcp.tool(
    name="search_restaurants",
    description=(
        "Search open restaurants and matching safe dishes (filtered by the user's diet and allergens). "
        "Supports city, cuisine, veg/diet filter, max_price, min_rating, max_eta, spice range, and keyword query."
    ),
)
def search_restaurants(
    city: Optional[str] = None,
    cuisine: Optional[str] = None,
    veg: Optional[DietType] = None,
    max_price: Optional[float] = None,
    min_rating: Optional[float] = None,
    max_eta: Optional[int] = None,
    min_spice: Optional[int] = None,
    max_spice: Optional[int] = None,
    query: Optional[str] = None,
    limit: int = 12,
) -> SearchRestaurantsOut:
    with SessionLocal() as db:
        user = _get_authenticated_user(db)
        try:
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
        except service.ServiceError as exc:
            raise ToolError(f"[{exc.code}] {exc.message}") from exc


@mcp.tool(
    name="get_menu",
    description=(
        "Get a restaurant's menu by restaurant_id (e.g. R001). "
        "Each dish includes ETA, allergens, veg_type, jain_friendly, spice_level, and whether it is allowed for the user."
    ),
)
def get_menu(restaurant_id: str, only_allowed: bool = False) -> MenuOut:
    with SessionLocal() as db:
        user = _get_authenticated_user(db)
        try:
            return service.get_menu(db, user, restaurant_id, only_allowed=only_allowed)
        except service.ServiceError as exc:
            raise ToolError(f"[{exc.code}] {exc.message}") from exc


@mcp.tool(
    name="add_to_cart",
    description=(
        "Set the exact quantity for a dish (by dish_id, e.g. D0001) in the user's cart. "
        "Setting quantity=0 removes the item. One restaurant per cart. "
        "Blocks allergens, diet violations, and closed restaurants."
    ),
)
def add_to_cart(dish_id: str, quantity: int) -> CartOut:
    with SessionLocal() as db:
        user = _get_authenticated_user(db)
        try:
            return service.add_to_cart(db, user, dish_id, quantity)
        except service.ServiceError as exc:
            raise ToolError(f"[{exc.code}] {exc.message}") from exc


@mcp.tool(
    name="view_cart",
    description="View the authenticated user's current cart, total, ETA, and any budget/high-value warnings.",
)
def view_cart() -> CartOut:
    with SessionLocal() as db:
        user = _get_authenticated_user(db)
        return service.view_cart(db, user)


@mcp.tool(
    name="preview_order",
    description=(
        "Validate the cart and generate a single-use confirmation_id valid for 5 minutes. "
        "If the total exceeds 2000 rupees, the first call returns status='needs_high_value_confirmation' "
        "with no confirmation_id; only pass confirm_high_value=true after explicit user reconfirmation. "
        "Pass max_total when the user stated a hard price limit in their request."
    ),
)
def preview_order(
    confirm_high_value: bool = False,
    max_total: Optional[float] = None,
) -> PreviewOrderOut:
    with SessionLocal() as db:
        user = _get_authenticated_user(db)
        try:
            return service.preview_order(
                db,
                user,
                confirm_high_value=confirm_high_value,
                max_total=max_total,
            )
        except service.ServiceError as exc:
            raise ToolError(f"[{exc.code}] {exc.message}") from exc


@mcp.tool(
    name="place_order",
    description=(
        "Place the order using the single-use confirmation_id from preview_order. "
        "Fails without a valid, unexpired, unused confirmation matching the exact current cart. "
        "Never changes the delivery address."
    ),
)
def place_order(confirmation_id: str) -> OrderOut:
    with SessionLocal() as db:
        user = _get_authenticated_user(db)
        try:
            return service.place_order(db, user, confirmation_id)
        except service.ServiceError as exc:
            raise ToolError(f"[{exc.code}] {exc.message}") from exc


@mcp.tool(
    name="track_order",
    description="Track status (PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY, DELIVERED, or CANCELLED) of the user's own order.",
)
def track_order(order_id: str) -> OrderOut:
    with SessionLocal() as db:
        user = _get_authenticated_user(db)
        try:
            return service.track_order(db, user, order_id)
        except service.ServiceError as exc:
            raise ToolError(f"[{exc.code}] {exc.message}") from exc


@mcp.tool(
    name="cancel_order",
    description="Cancel the user's own order. Allowed only while status is PLACED or ACCEPTED.",
)
def cancel_order(order_id: str, reason: Optional[str] = None) -> CancelOrderOut:
    with SessionLocal() as db:
        user = _get_authenticated_user(db)
        try:
            return service.cancel_order(db, user, order_id, reason=reason)
        except service.ServiceError as exc:
            raise ToolError(f"[{exc.code}] {exc.message}") from exc


def build_mcp_app():
    """Return the Starlette Streamable HTTP sub-application serving at /mcp."""
    if config.MCP_ALLOWED_HOSTS:
        hosts = list(config.MCP_ALLOWED_HOSTS)
        for local in ("127.0.0.1:*", "localhost:*", "testserver"):
            if local not in hosts:
                hosts.append(local)
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=hosts,
            validate_host=True,
            validate_origin=False,
        )
    else:
        security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    return mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=security,
    )
