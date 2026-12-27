"""Unit tests for Genie's safety guards (reasoning stripping, extraction, tool validation, confirmation gate)."""

from __future__ import annotations

from app.genie import (
    _validate_tool_call,
    extract_price_cap,
    extract_restrictions,
    is_affirmative,
)
from app.llm import strip_reasoning


def test_strip_reasoning_removes_thought_blocks():
    raw = "<think>secret chain of thought</think>Hello! Here are veg options."
    assert strip_reasoning(raw) == "Hello! Here are veg options."

    gemma = "<|channel>thought\nLet me call search_restaurants.<channel|>Found 3 places."
    assert strip_reasoning(gemma) == "Found 3 places."

    unclosed = "Answer prefix<thought>partial hidden reasoning"
    assert strip_reasoning(unclosed) == "Answer prefix"


def test_extract_restrictions_and_price_cap():
    diet, allergens = extract_restrictions(
        "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian"
    )
    assert diet == "veg"
    assert "peanut" in allergens
    assert extract_price_cap("order something spicy under 300") == 300.0

    diet2, allergens2 = extract_restrictions("strictly jain and I'm allergic to shellfish")
    assert diet2 == "jain"
    assert "shellfish" in allergens2

    assert extract_price_cap("get me a light jain lunch") is None


def test_negated_restrictions_ignored():
    assert extract_restrictions("I'm not allergic to peanuts") == (None, [])
    assert extract_restrictions("I am not allergic to shellfish") == (None, [])
    assert extract_restrictions("I'm no longer allergic to dairy") == (None, [])
    assert extract_restrictions("don't worry, I don't have a peanut allergy") == (None, [])
    assert extract_restrictions("I am not vegetarian, I eat chicken") == (None, [])
    # Mixed clause: keep positive restriction, ignore negated one
    diet, allergens = extract_restrictions("I am allergic to shellfish, but not allergic to peanuts")
    assert diet is None
    assert allergens == ["shellfish"]


def test_affirmative_detection():
    assert is_affirmative("yes") is True
    assert is_affirmative("Yes, please place the order!") is True
    assert is_affirmative("confirm") is True
    assert is_affirmative("go ahead") is True
    assert is_affirmative("no, cancel that") is False
    assert is_affirmative("wait, can I change the spice?") is False
    assert is_affirmative("I want biryani") is False


def test_validate_tool_call_rejects_bad_name_json_and_schema():
    schemas = {
        "add_to_cart": {
            "type": "object",
            "properties": {
                "dish_id": {"type": "string"},
                "quantity": {"type": "integer"},
            },
            "required": ["dish_id", "quantity"],
        }
    }
    args, err = _validate_tool_call("change_address", "{}", schemas)
    assert args is None and "Invalid tool name" in err

    args, err = _validate_tool_call("add_to_cart", "{bad json", schemas)
    assert args is None and "Invalid JSON" in err

    args, err = _validate_tool_call("add_to_cart", '{"dish_id":"D0001"}', schemas)
    assert args is None and "required" in err

    args, err = _validate_tool_call("add_to_cart", '{"dish_id":"D0001","quantity":"two"}', schemas)
    assert args is None and "integer" in err

    args, err = _validate_tool_call("add_to_cart", '{"dish_id":"D0001","quantity":2}', schemas)
    assert err is None and args == {"dish_id": "D0001", "quantity": 2}
