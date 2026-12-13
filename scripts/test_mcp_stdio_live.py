"""
Live End-to-End MCP Stdio Subprocess Verifier.

Spawns `python mcp_server/server.py` as a real stdio subprocess (identical to how
Claude Desktop and Claude Code launch MCP servers) and verifies:
1. `initialize` handshake
2. `tools/list` (all 8 core shopping tools + helpers registered)
3. `search_products`, `get_product`, `view_cart`, `get_my_orders` against live PostgreSQL
4. `place_order` without backend confirmation is strictly rejected (`CONFIRMATION_REQUIRED`)

Usage:
    python scripts/test_mcp_stdio_live.py
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SERVER_SCRIPT = PROJECT_ROOT / "mcp_server" / "server.py"


def main() -> None:
    proc = subprocess.Popen(
        [sys.executable, str(SERVER_SCRIPT)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        cwd=str(PROJECT_ROOT),
    )
    assert proc.stdin is not None and proc.stdout is not None

    def send(req: dict) -> dict:
        proc.stdin.write(json.dumps(req) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        if not line:
            err = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"MCP server exited prematurely. stderr={err}")
        return json.loads(line)

    try:
        # 1. Initialize handshake (matching Claude Desktop 2025-03-26 protocol)
        init_r = send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "mcp-live-test", "version": "1.0"}},
            }
        )
        print(f"[1] initialize      -> OK ({init_r['result']['serverInfo']['name']} v{init_r['result']['serverInfo']['version']})")

        # 2. tools/list
        list_r = send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = [t["name"] for t in list_r["result"]["tools"]]
        required_8 = {
            "search_products",
            "get_product",
            "add_to_cart",
            "view_cart",
            "place_order",
            "track_order",
            "start_return",
            "get_my_orders",
        }
        assert required_8.issubset(set(tools)), f"Missing required tools: {required_8 - set(tools)}"
        print(f"[2] tools/list      -> OK ({len(tools)} tools registered: {', '.join(tools)})")

        # 3. search_products (live PostgreSQL)
        search_r = send(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "search_products",
                    "arguments": {"category": "Shirts", "colour": "Black", "size": "40", "max_price": 1500},
                },
            }
        )
        if "result" not in search_r:
            err = search_r.get("error", search_r)
            raise RuntimeError(
                f"MCP search_products failed (check internet/DNS connectivity to Supabase): {err}"
            )
        search_data = json.loads(search_r["result"]["content"][0]["text"])
        assert search_data["ok"] is True
        first_prod = search_data["data"]["products"][0]
        print(
            f"[3] search_products -> OK ({search_data['data']['total_matches']} matches; "
            f"first: #{first_prod['product_id']} {first_prod['brand']} {first_prod['name']} @ INR {first_prod['price']})"
        )

        # 4. get_product
        prod_r = send(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "get_product", "arguments": {"product_id": first_prod["product_id"]}},
            }
        )
        prod_data = json.loads(prod_r["result"]["content"][0]["text"])
        assert prod_data["ok"] is True
        sizes = prod_data["data"].get("sizes") or prod_data["data"].get("variants") or []
        print(f"[4] get_product     -> OK (sizes/variants: {len(sizes)})")

        # 5. view_cart & get_my_orders
        cart_r = send({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "view_cart", "arguments": {}}})
        cart_data = json.loads(cart_r["result"]["content"][0]["text"])
        assert cart_data["ok"] is True
        print(f"[5] view_cart       -> OK (items: {cart_data['data']['total_quantity']}, total: INR {cart_data['data']['total']})")

        orders_r = send({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "get_my_orders", "arguments": {}}})
        orders_data = json.loads(orders_r["result"]["content"][0]["text"])
        assert orders_data["ok"] is True
        print(f"[6] get_my_orders   -> OK (customer_id={orders_data['data']['customer_id']}, orders={orders_data['data']['total_orders']})")

        # 6. place_order without confirmation -> MUST FAIL
        place_r = send({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "place_order", "arguments": {}}})
        place_data = json.loads(place_r["result"]["content"][0]["text"])
        assert place_r["result"]["isError"] is True and place_data["error_code"] == "CONFIRMATION_REQUIRED"
        print(f"[7] place_order     -> OK (blocked unconfirmed order with {place_data['error_code']})")

        print("\nALL 7 LIVE MCP STDIO CHECKS PASSED!")
    finally:
        proc.terminate()
        proc.wait(timeout=5)


if __name__ == "__main__":
    main()
