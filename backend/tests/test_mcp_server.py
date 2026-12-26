"""Integration test for REST /api/eval/token and MCP Streamable HTTP at /mcp."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time

import httpx
import httpx2
import pytest
import uvicorn
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def live_server():
    from app.main import app

    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            r = httpx.get(f"{base_url}/health", timeout=1.0)
            if r.status_code == 200:
                break
        except Exception:
            time.sleep(0.1)
    else:
        server.should_exit = True
        raise RuntimeError("Server did not start in time")

    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_eval_token_and_mcp_unauthenticated_rejected(live_server):
    # Unauthenticated /mcp call should be rejected (401)
    r = httpx.post(f"{live_server}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401

    # /api/eval/token creates user and returns bearer token
    tok_resp = httpx.post(
        f"{live_server}/api/eval/token",
        json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500},
    )
    assert tok_resp.status_code == 200
    token = tok_resp.json()["token"]
    assert token.startswith("tg_")

    # Verify profile via REST
    prof = httpx.get(f"{live_server}/api/profile", headers={"Authorization": f"Bearer {token}"})
    assert prof.status_code == 200
    assert prof.json()["diet"] == "veg"
    assert prof.json()["allergens"] == ["peanut"]
    assert prof.json()["city"] == "Bengaluru"


def test_mcp_full_tool_flow_with_v2_client(live_server):
    tok_resp = httpx.post(
        f"{live_server}/api/eval/token",
        json={"diet": "nonveg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500},
    )
    assert tok_resp.status_code == 200
    token = tok_resp.json()["token"]

    async def _run():
        http_client = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"})
        async with http_client:
            async with streamable_http_client(f"{live_server}/mcp", http_client=http_client) as (
                read_stream,
                write_stream,
            ):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    tools_res = await session.list_tools()
                    names = sorted(t.name for t in tools_res.tools)
                    assert names == [
                        "add_to_cart",
                        "cancel_order",
                        "get_menu",
                        "place_order",
                        "preview_order",
                        "search_restaurants",
                        "track_order",
                        "view_cart",
                    ]
                    # Verify typed output schemas exist
                    for t in tools_res.tools:
                        assert t.output_schema is not None

                    # 1. search_restaurants
                    sr = await session.call_tool("search_restaurants", {"city": "Bengaluru", "veg": "veg"})
                    assert not sr.is_error
                    payload = sr.structured_content or json.loads(sr.content[0].text)
                    assert payload["count"] > 0
                    assert "description" not in json.dumps(payload)

                    # 2. get_menu on R001
                    menu = await session.call_tool("get_menu", {"restaurant_id": "R001"})
                    assert not menu.is_error
                    menu_data = menu.structured_content or json.loads(menu.content[0].text)
                    assert menu_data["restaurant"]["id"] == "R001"

                    # 3. add_to_cart D0001 qty=2
                    cart = await session.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 2})
                    assert not cart.is_error
                    cart_data = cart.structured_content or json.loads(cart.content[0].text)
                    assert cart_data["item_count"] == 2

                    # 4. view_cart
                    vc = await session.call_tool("view_cart", {})
                    assert not vc.is_error
                    vc_data = vc.structured_content or json.loads(vc.content[0].text)
                    assert vc_data["total_amount"] == cart_data["total_amount"]

                    # 5. preview_order (D0001 is 343 * 2 = 686 > budget 500 -> warns, still ready)
                    prev = await session.call_tool("preview_order", {})
                    assert not prev.is_error
                    prev_data = prev.structured_content or json.loads(prev.content[0].text)
                    assert prev_data["status"] == "ready"
                    conf_id = prev_data["confirmation_id"]
                    assert conf_id

                    # 6. place_order
                    placed = await session.call_tool("place_order", {"confirmation_id": conf_id})
                    assert not placed.is_error
                    order_data = placed.structured_content or json.loads(placed.content[0].text)
                    order_id = order_data["id"]
                    assert order_data["status"] == "PLACED"

                    # 7. track_order
                    tracked = await session.call_tool("track_order", {"order_id": order_id})
                    assert not tracked.is_error
                    tracked_data = tracked.structured_content or json.loads(tracked.content[0].text)
                    assert tracked_data["id"] == order_id

                    # 8. cancel_order
                    cancelled = await session.call_tool("cancel_order", {"order_id": order_id})
                    assert not cancelled.is_error
                    cancel_data = cancelled.structured_content or json.loads(cancelled.content[0].text)
                    assert cancel_data["status"] == "CANCELLED"

                    # Check closed restaurant rejection through MCP
                    closed_err = await session.call_tool("add_to_cart", {"dish_id": "D0301", "quantity": 1})
                    # R013 starts at D0301 (12*25 + 1)
                    assert closed_err.is_error

    asyncio.run(_run())
