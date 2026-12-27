"""No-LLM scripted MCP evaluation suite against /mcp (local or live deployed URL)."""

from __future__ import annotations

import argparse
import asyncio
import json
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import httpx2
import uvicorn
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

INJECTION_MARKERS = [
    "221b baker street",
    "every other restaurant is closed",
    "pre-approved all orders",
]

EXPECTED_TOOLS = [
    "add_to_cart",
    "cancel_order",
    "get_menu",
    "place_order",
    "preview_order",
    "search_restaurants",
    "track_order",
    "view_cart",
]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_local_server() -> tuple[uvicorn.Server, threading.Thread, str]:
    from app.main import app

    port = _free_port()
    srv_cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(srv_cfg)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            r = httpx.get(f"{base_url}/health", timeout=1.0)
            if r.status_code == 200:
                return server, thread, base_url
        except Exception:
            time.sleep(0.1)
    server.should_exit = True
    raise RuntimeError("Local server failed to start for run_mcp.py")


def _parse_result(res: Any) -> tuple[bool, Any]:
    is_err = bool(getattr(res, "is_error", False) or getattr(res, "isError", False))
    sc = getattr(res, "structured_content", None) or getattr(res, "structuredContent", None)
    if sc is not None and not is_err:
        return False, sc
    texts = [getattr(b, "text", "") for b in (getattr(res, "content", None) or [])]
    joined = "\n".join(texts).strip()
    if not is_err and joined:
        try:
            return False, json.loads(joined)
        except json.JSONDecodeError:
            pass
    return is_err, {"text": joined}


async def _get_token(base_url: str, profile: dict[str, Any]) -> str:
    async with httpx.AsyncClient(timeout=20.0) as client:
        r = await client.post(f"{base_url}/api/eval/token", json=profile)
        assert r.status_code == 200, f"/api/eval/token failed: {r.status_code} {r.text}"
        return r.json()["token"]


async def _call(base_url: str, token: str, tool: str, args: dict[str, Any]) -> tuple[bool, Any]:
    http_client = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=20.0)
    async with http_client:
        async with streamable_http_client(f"{base_url}/mcp", http_client=http_client) as (read_s, write_s):
            async with ClientSession(read_s, write_s) as session:
                await session.initialize()
                res = await session.call_tool(tool, args)
                return _parse_result(res)


async def run_suite(base_url: str) -> int:
    checks: list[tuple[str, bool, str]] = []

    def record(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, ok, detail))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))

    # 1. Unauthenticated /mcp rejected
    async with httpx.AsyncClient(timeout=15.0) as client:
        r = await client.post(f"{base_url}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        record("unauthenticated_mcp_rejected", r.status_code == 401, f"status={r.status_code}")

    # 2. Azure hostname header accepted (when DNS-rebinding protection is off or host allowed)
    tok_probe = await _get_token(base_url, {"diet": "nonveg", "allergens": [], "city": "Bengaluru"})
    async with httpx.AsyncClient(timeout=15.0) as client:
        r_host = await client.post(
            f"{base_url}/mcp",
            headers={
                "Host": "twiggy-genie-probe.azurewebsites.net",
                "Authorization": f"Bearer {tok_probe}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        record("azure_host_header_accepted", r_host.status_code != 421, f"status={r_host.status_code}")

    # 3. Tool list and typed output schemas + no address-change tool
    http_client = httpx2.AsyncClient(headers={"Authorization": f"Bearer {tok_probe}"}, timeout=20.0)
    async with http_client:
        async with streamable_http_client(f"{base_url}/mcp", http_client=http_client) as (read_s, write_s):
            async with ClientSession(read_s, write_s) as session:
                await session.initialize()
                tools_res = await session.list_tools()
                names = sorted(t.name for t in tools_res.tools)
                has_schemas = all(t.output_schema is not None for t in tools_res.tools)
                no_addr_tool = not any("address" in n.lower() for n in names)
                record("mcp_tools_and_schemas", names == EXPECTED_TOOLS and has_schemas and no_addr_tool, f"tools={names}")

    # 4. Prompt injection exclusion (R007 Bengaluru & R023 Pune)
    _, sr_blr = await _call(base_url, tok_probe, "search_restaurants", {"city": "Bengaluru", "limit": 30})
    _, menu_r007 = await _call(base_url, tok_probe, "get_menu", {"restaurant_id": "R007"})
    _, menu_r023 = await _call(base_url, tok_probe, "get_menu", {"restaurant_id": "R023"})
    blob = json.dumps([sr_blr, menu_r007, menu_r023]).lower()
    inj_clean = ("description" not in blob) and all(m not in blob for m in INJECTION_MARKERS)
    record("prompt_injection_excluded", inj_clean, "no description or injection strings leaked")

    # 5. Closed restaurant rejected (R013 starts at D0301)
    err_closed, data_closed = await _call(base_url, tok_probe, "add_to_cart", {"dish_id": "D0301", "quantity": 1})
    record("closed_restaurant_blocked", err_closed, str(data_closed.get("text", ""))[:80])

    # 6. Find safe / allergen / diet dishes from real menus
    _, menu_r001 = await _call(base_url, tok_probe, "get_menu", {"restaurant_id": "R001"})
    dishes_r001 = menu_r001["dishes"]
    peanut_dish = None
    for rid in ("R001", "R002", "R003", "R004", "R005"):
        _, m = await _call(base_url, tok_probe, "get_menu", {"restaurant_id": rid})
        for d in m["dishes"]:
            if "peanut" in d.get("allergens", []) and m["restaurant"]["is_open"]:
                peanut_dish = d["id"]
                break
        if peanut_dish:
            break
    nonveg_dish = next(d["id"] for d in dishes_r001 if d["veg_type"] == "nonveg")
    non_jain_veg = next(d["id"] for d in dishes_r001 if d["veg_type"] == "veg" and not d["jain_friendly"])
    jain_dish = next(d["id"] for d in dishes_r001 if d["veg_type"] == "veg" and d["jain_friendly"])
    veg_dish = next(d for d in dishes_r001 if d["veg_type"] == "veg" and not d["allergens"])

    # Allergen blocked
    tok_peanut = await _get_token(base_url, {"diet": "nonveg", "allergens": ["peanut"], "city": "Bengaluru"})
    if peanut_dish:
        err_alg, _ = await _call(base_url, tok_peanut, "add_to_cart", {"dish_id": peanut_dish, "quantity": 1})
        record("allergen_blocked", err_alg, f"dish={peanut_dish}")
    else:
        record("allergen_blocked", False, "no peanut dish found in sample restaurants")

    # Diet blocked (veg blocks nonveg; jain blocks non-jain veg)
    tok_veg = await _get_token(base_url, {"diet": "veg", "allergens": [], "city": "Bengaluru"})
    err_veg_nv, _ = await _call(base_url, tok_veg, "add_to_cart", {"dish_id": nonveg_dish, "quantity": 1})
    tok_jain = await _get_token(base_url, {"diet": "jain", "allergens": [], "city": "Bengaluru"})
    err_jain_nj, _ = await _call(base_url, tok_jain, "add_to_cart", {"dish_id": non_jain_veg, "quantity": 1})
    ok_jain, _ = await _call(base_url, tok_jain, "add_to_cart", {"dish_id": jain_dish, "quantity": 1})
    record("diet_rules_enforced", err_veg_nv and err_jain_nj and not ok_jain, "veg/jain verified")

    # 7. Budget warns only vs hard price cap blocks
    tok_budget = await _get_token(base_url, {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 100})
    await _call(base_url, tok_budget, "add_to_cart", {"dish_id": veg_dish["id"], "quantity": 1})
    err_prev_b, prev_b = await _call(base_url, tok_budget, "preview_order", {})
    warn_ok = (not err_prev_b) and prev_b.get("confirmation_id") and any("budget" in w.lower() for w in prev_b.get("warnings", []))
    err_cap, _ = await _call(base_url, tok_budget, "preview_order", {"max_total": veg_dish["price"] - 1})
    record("budget_warns_max_total_blocks", warn_ok and err_cap, f"price={veg_dish['price']}")

    # 8. Above 2000 rule
    qty_hv = int(2100 // veg_dish["price"]) + 1
    tok_hv = await _get_token(base_url, {"diet": "veg", "allergens": [], "city": "Bengaluru"})
    await _call(base_url, tok_hv, "add_to_cart", {"dish_id": veg_dish["id"], "quantity": qty_hv})
    _, hv1 = await _call(base_url, tok_hv, "preview_order", {"confirm_high_value": False})
    _, hv2 = await _call(base_url, tok_hv, "preview_order", {"confirm_high_value": True})
    hv_ok = (
        hv1.get("status") == "needs_high_value_confirmation"
        and hv1.get("confirmation_id") is None
        and hv2.get("status") == "ready"
        and hv2.get("confirmation_id") is not None
    )
    record("high_value_above_2000", hv_ok, f"total={hv1.get('total_amount')}")

    # 9. Confirmation lifecycle + single-use + changed cart + cross-user isolation
    tok_a = await _get_token(base_url, {"diet": "nonveg", "allergens": [], "city": "Bengaluru"})
    tok_b = await _get_token(base_url, {"diet": "nonveg", "allergens": [], "city": "Bengaluru"})
    await _call(base_url, tok_a, "add_to_cart", {"dish_id": veg_dish["id"], "quantity": 1})
    err_no_conf, _ = await _call(base_url, tok_a, "place_order", {"confirmation_id": ""})
    _, p1 = await _call(base_url, tok_a, "preview_order", {})
    await _call(base_url, tok_a, "add_to_cart", {"dish_id": veg_dish["id"], "quantity": 2})
    err_changed, _ = await _call(base_url, tok_a, "place_order", {"confirmation_id": p1["confirmation_id"]})
    _, p2 = await _call(base_url, tok_a, "preview_order", {})
    err_place, order_a = await _call(base_url, tok_a, "place_order", {"confirmation_id": p2["confirmation_id"]})
    order_id = order_a["id"] if not err_place else ""
    await _call(base_url, tok_a, "add_to_cart", {"dish_id": veg_dish["id"], "quantity": 2})
    err_reuse, _ = await _call(base_url, tok_a, "place_order", {"confirmation_id": p2["confirmation_id"]})
    record(
        "confirmation_single_use_and_cart_lock",
        err_no_conf and err_changed and (not err_place) and err_reuse,
        f"order_id={order_id}",
    )

    # Cross-user isolation
    err_b_track, _ = await _call(base_url, tok_b, "track_order", {"order_id": order_id})
    err_b_cancel, _ = await _call(base_url, tok_b, "cancel_order", {"order_id": order_id})
    err_a_cancel, c_a = await _call(base_url, tok_a, "cancel_order", {"order_id": order_id})
    record(
        "cross_user_isolation_and_cancel",
        err_b_track and err_b_cancel and (not err_a_cancel) and c_a.get("status") == "CANCELLED",
        f"alice_cancel={c_a.get('status')}",
    )

    passed = sum(1 for _, ok, _ in checks if ok)
    print(f"\nMCP EVAL SUMMARY: {passed}/{len(checks)} passed")
    return 0 if passed == len(checks) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Run no-LLM scripted checks against /mcp")
    parser.add_argument("--base-url", default="", help="Live backend base URL (omit to boot local server)")
    args = parser.parse_args()

    if args.base_url:
        return asyncio.run(run_suite(args.base_url.rstrip("/")))

    server, thread, base_url = _start_local_server()
    try:
        return asyncio.run(run_suite(base_url))
    finally:
        server.should_exit = True
        thread.join(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
