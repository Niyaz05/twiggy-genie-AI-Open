"""Typed Pydantic v2 schemas shared by REST API and MCP tools."""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

DietType = Literal["veg", "jain", "eggetarian", "nonveg"]
VegType = Literal["veg", "egg", "nonveg"]


# --- Auth & Profile ---


class SignupIn(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=4, max_length=255)
    name: str = Field(default="Guest", max_length=255)
    address: str = Field(default="City Centre", max_length=500)
    city: str = Field(default="Bengaluru", max_length=100)
    lat: Optional[float] = None
    lng: Optional[float] = None
    diet: DietType = "nonveg"
    allergens: list[str] = Field(default_factory=list)
    budget: Optional[float] = Field(default=None, ge=0)


class LoginIn(BaseModel):
    email: str
    password: str


class ProfileUpdateIn(BaseModel):
    name: Optional[str] = Field(default=None, max_length=255)
    address: Optional[str] = Field(default=None, max_length=500)
    city: Optional[str] = Field(default=None, max_length=100)
    lat: Optional[float] = None
    lng: Optional[float] = None
    diet: Optional[DietType] = None
    allergens: Optional[list[str]] = None
    budget: Optional[float] = Field(default=None, ge=0)


class UserProfileOut(BaseModel):
    id: int
    email: str
    name: str
    address: str
    city: str
    lat: float
    lng: float
    location_is_custom: bool = False
    diet: str
    allergens: list[str]
    budget: Optional[float] = None


class LocationSetIn(BaseModel):
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)
    confirm_city_switch: bool = False


class LocationUpdateOut(BaseModel):
    status: Literal["updated", "out_of_range", "needs_city_switch_confirmation"]
    changed: bool
    city_changed: bool = False
    cart_cleared: bool = False
    confirmations_cancelled: int = 0
    current_city: str
    nearest_city: Optional[str] = None
    distance_km: Optional[float] = None
    cart_item_count: int = 0
    message: str
    user: UserProfileOut


class AuthOut(BaseModel):
    token: str
    user: UserProfileOut


class EvalTokenIn(BaseModel):
    diet: DietType = "nonveg"
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: Optional[float] = Field(default=None, ge=0)


class EvalTokenOut(BaseModel):
    token: str


# --- Catalog (NEVER includes restaurant description) ---


class DishOut(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: float
    prep_minutes: int
    rating: float
    eta_minutes: int
    is_allowed: bool = True
    blocked_reason: Optional[str] = None


class RestaurantOut(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    distance_km: float
    eta_minutes_min: Optional[int] = None
    matching_dishes: list[DishOut] = Field(default_factory=list)


class SearchRestaurantsOut(BaseModel):
    city: str
    count: int
    restaurants: list[RestaurantOut]


class MenuOut(BaseModel):
    restaurant: RestaurantOut
    dishes: list[DishOut]
    count: int


# --- Cart ---


class CartItemOut(BaseModel):
    dish_id: str
    dish_name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    quantity: int
    unit_price: float
    line_total: float
    prep_minutes: int


class CartOut(BaseModel):
    restaurant_id: Optional[str] = None
    restaurant_name: Optional[str] = None
    restaurant_is_open: Optional[bool] = None
    items: list[CartItemOut] = Field(default_factory=list)
    item_count: int = 0
    total_amount: float = 0.0
    eta_minutes: Optional[int] = None
    warnings: list[str] = Field(default_factory=list)


# --- Orders ---


class PreviewOrderOut(BaseModel):
    status: Literal["ready", "needs_high_value_confirmation"]
    confirmation_id: Optional[str] = None
    expires_at: Optional[datetime] = None
    confirm_ttl_seconds: int = 300
    restaurant_id: str
    restaurant_name: str
    delivery_address: str
    items: list[CartItemOut]
    total_amount: float
    eta_minutes: int
    diet_checked: str = "nonveg"
    allergens_checked: list[str] = Field(default_factory=list)
    safety_check_passed: bool = True
    is_high_value: bool = False
    high_value_threshold: float = 2000.0
    warnings: list[str] = Field(default_factory=list)
    message: str


class OrderTimelineStepOut(BaseModel):
    status: str
    label: str
    at: datetime
    reached: bool


class OrderItemOut(BaseModel):
    dish_id: str
    dish_name: str
    quantity: int
    unit_price: float
    line_total: float
    veg_type: str
    jain_friendly: bool
    allergens: list[str]


class OrderOut(BaseModel):
    id: str
    restaurant_id: str
    restaurant_name: str
    delivery_address: str
    city: str
    status: str
    total_amount: float
    eta_minutes: int
    eta_remaining_seconds: int = 0
    placed_at: datetime
    cancelled_at: Optional[datetime] = None
    cancel_reason: Optional[str] = None
    can_cancel: bool
    timeline: list[OrderTimelineStepOut] = Field(default_factory=list)
    items: list[OrderItemOut]


class CancelOrderOut(BaseModel):
    order_id: str
    status: str
    cancelled_at: datetime
    message: str


class UsualItemOut(BaseModel):
    dish_id: str
    dish_name: str
    restaurant_id: str
    restaurant_name: str
    price: float
    veg_type: str
    jain_friendly: bool
    allergens: list[str]
    order_count: int
    last_ordered_at: datetime
    is_allowed: bool
    blocked_reason: Optional[str] = None


# --- Feedback (REST only; comments never go to LLM) ---


class FeedbackIn(BaseModel):
    kind: Literal["chat_reply", "order_rating"]
    target_id: Optional[str] = Field(default=None, max_length=100)
    order_id: Optional[str] = Field(default=None, max_length=64)
    vote: Optional[Literal["up", "down"]] = None
    rating: Optional[int] = Field(default=None, ge=1, le=5)
    comment: Optional[str] = Field(default=None, max_length=1000)


class FeedbackOut(BaseModel):
    id: int
    kind: str
    target_id: Optional[str] = None
    order_id: Optional[str] = None
    vote: Optional[str] = None
    rating: Optional[int] = None
    comment: Optional[str] = None
    created_at: datetime
