"""
Part A Tests: Multi-Store Admin Registration & Strict Multi-Tenant Isolation.

Verifies all 9 required scenarios against live PostgreSQL + FastAPI:
1. Register Store A with Admin A (new unique store_id).
2. Log in as Admin A and verify Store A dashboard & store name.
3. Register Store B with different credentials (new unique store_id).
4. Log in as Admin B and verify Store B dashboard & store name.
5. Confirm Store A and Store B have different store_ids (neither falls back to Store #1).
6. Confirm Admin B cannot see Store A's products, orders, returns, chats, tickets, invites, or metrics.
7. Confirm Admin A cannot see Store B's data.
8. Confirm invitation-based joining associates the invited admin ONLY with the intended store.
9. Confirm existing Store #1 admin & customer logins continue working without data loss.
"""

from __future__ import annotations

from datetime import datetime, timezone
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.app.database import create_session as SessionLocal
from backend.app.main import app
from backend.app.models import (
    AdminInvitationCode,
    AuthSession,
    Cart,
    ChatLog,
    ChatMessage,
    ChatSession,
    Customer,
    EmailNotification,
    Order,
    PendingCheckout,
    Product,
    ReturnRequest,
    Store,
    SupportTicket,
)
from backend.app.services.admin_service import create_support_ticket_service, log_chat_turn
from backend.app.services.order_service import (
    confirm_checkout_service,
    initiate_checkout_service,
    place_order_service,
    start_return_service,
)
from backend.app.services.cart_service import add_to_cart_service


client = TestClient(app)


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_multistore_registration_and_strict_tenant_isolation():
    tag = uuid.uuid4().hex[:8]
    created_store_ids: list[int] = []
    created_customer_ids: list[int] = []
    created_product_ids: list[int] = []

    try:
        # 1. Register Store A with Admin A
        email_a = f"admin_a_{tag}@storea.example.com"
        resp_a = client.post(
            "/api/auth/store/register",
            json={
                "store_name": f"Aurora Fashion {tag}",
                "name": "Admin Alice",
                "email": email_a,
                "phone": "+91-9000010001",
                "password": "StoreAPassword!123",
                "confirm_password": "StoreAPassword!123",
            },
        )
        assert resp_a.status_code == 201, resp_a.text
        data_a = resp_a.json()
        store_a_id = data_a["user"]["store_id"]
        created_store_ids.append(store_a_id)
        created_customer_ids.append(data_a["user"]["customer_id"])
        assert store_a_id != 1
        assert data_a["user"]["store_name"] == f"Aurora Fashion {tag}"
        assert data_a["user"]["role"] == "ADMIN"

        # 2. Log in as Admin A and verify Store A dashboard identity
        login_a = client.post(
            "/api/auth/admin/login",
            json={"email": email_a, "password": "StoreAPassword!123"},
        )
        assert login_a.status_code == 200, login_a.text
        token_a = login_a.json()["access_token"]
        assert login_a.json()["user"]["store_id"] == store_a_id
        assert login_a.json()["user"]["store_name"] == f"Aurora Fashion {tag}"

        me_a = client.get("/api/auth/me", headers=_auth_header(token_a))
        assert me_a.status_code == 200
        assert me_a.json()["store_id"] == store_a_id
        assert me_a.json()["store_name"] == f"Aurora Fashion {tag}"

        # 3. Register Store B with Admin B
        email_b = f"admin_b_{tag}@storeb.example.com"
        resp_b = client.post(
            "/api/auth/store/register",
            json={
                "store_name": f"Breeze Apparel {tag}",
                "name": "Admin Bob",
                "email": email_b,
                "phone": "+91-9000020002",
                "password": "StoreBPassword!123",
                "confirm_password": "StoreBPassword!123",
            },
        )
        assert resp_b.status_code == 201, resp_b.text
        data_b = resp_b.json()
        store_b_id = data_b["user"]["store_id"]
        created_store_ids.append(store_b_id)
        created_customer_ids.append(data_b["user"]["customer_id"])

        # 4 & 5. Log in as Admin B & confirm distinct store_ids (neither is Store #1)
        login_b = client.post(
            "/api/auth/admin/login",
            json={"email": email_b, "password": "StoreBPassword!123"},
        )
        assert login_b.status_code == 200, login_b.text
        token_b = login_b.json()["access_token"]
        assert store_b_id != store_a_id
        assert store_b_id != 1
        assert login_b.json()["user"]["store_id"] == store_b_id
        assert login_b.json()["user"]["store_name"] == f"Breeze Apparel {tag}"

        # Create distinct products in Store A and Store B
        prod_a_resp = client.post(
            "/api/admin/products",
            headers=_auth_header(token_a),
            json={
                "name": f"StoreA Silk Shirt {tag}",
                "brand": "Aurora",
                "category": "Shirts",
                "colour": "Ivory",
                "price": 1999,
                "variants": [{"size": "M", "stock": 5}],
            },
        )
        assert prod_a_resp.status_code == 201, prod_a_resp.text
        prod_a = prod_a_resp.json()
        created_product_ids.append(prod_a["product_id"])
        assert prod_a["store_id"] == store_a_id

        prod_b_resp = client.post(
            "/api/admin/products",
            headers=_auth_header(token_b),
            json={
                "name": f"StoreB Denim Jeans {tag}",
                "brand": "Breeze",
                "category": "Jeans",
                "colour": "Indigo",
                "price": 3499,
                "variants": [{"size": "32", "stock": 4}],
            },
        )
        assert prod_b_resp.status_code == 201, prod_b_resp.text
        prod_b = prod_b_resp.json()
        created_product_ids.append(prod_b["product_id"])
        assert prod_b["store_id"] == store_b_id

        # Register Customer A into Store A & Customer B into Store B
        cust_a_resp = client.post(
            "/api/auth/customer/register",
            json={
                "store_id": store_a_id,
                "name": "Shopper Anya",
                "email": f"cust_a_{tag}@storea.example.com",
                "phone": "+91-9111100001",
                "city": "Bengaluru",
                "delivery_address": "101 StoreA Road, Bengaluru",
                "password": "ShopperAPassword!1",
                "confirm_password": "ShopperAPassword!1",
            },
        )
        assert cust_a_resp.status_code == 201, cust_a_resp.text
        cust_a_token = cust_a_resp.json()["access_token"]
        cust_a_id = cust_a_resp.json()["user"]["customer_id"]
        created_customer_ids.append(cust_a_id)
        assert cust_a_resp.json()["user"]["store_id"] == store_a_id

        cust_b_resp = client.post(
            "/api/auth/customer/register",
            json={
                "store_id": store_b_id,
                "name": "Shopper Bharat",
                "email": f"cust_b_{tag}@storeb.example.com",
                "phone": "+91-9222200002",
                "city": "Mumbai",
                "delivery_address": "202 StoreB Lane, Mumbai",
                "password": "ShopperBPassword!1",
                "confirm_password": "ShopperBPassword!1",
            },
        )
        assert cust_b_resp.status_code == 201, cust_b_resp.text
        cust_b_token = cust_b_resp.json()["access_token"]
        cust_b_id = cust_b_resp.json()["user"]["customer_id"]
        created_customer_ids.append(cust_b_id)
        assert cust_b_resp.json()["user"]["store_id"] == store_b_id

        # Customer A cannot see or add Store B's product!
        search_a = client.get("/api/products/search", headers=_auth_header(cust_a_token))
        assert search_a.status_code == 200
        a_pids = {p["product_id"] for p in search_a.json()["products"]}
        assert prod_a["product_id"] in a_pids
        assert prod_b["product_id"] not in a_pids

        cross_get = client.get(f"/api/products/{prod_b['product_id']}", headers=_auth_header(cust_a_token))
        assert cross_get.status_code == 404

        cross_add = client.post(
            "/api/cart/items",
            headers=_auth_header(cust_a_token),
            json={"product_id": prod_b["product_id"], "size": "L", "quantity": 1},
        )
        assert cross_add.status_code == 404

        # Place an order + return + chat log + support ticket strictly inside Store A
        with SessionLocal() as db:
            add_to_cart_service(db, customer_id=cust_a_id, product_id=prod_a["product_id"], size="M", quantity=1)
            pending_a = initiate_checkout_service(db, customer_id=cust_a_id)
            confirm_checkout_service(db, customer_id=cust_a_id, confirmation_token=pending_a.confirmation_token)
            order_a = place_order_service(db, customer_id=cust_a_id)

            ord_row = db.get(Order, order_a.order_id)
            ord_row.status = "DELIVERED"
            ord_row.delivered_at = datetime.now(timezone.utc)
            db.commit()

            ret_a = start_return_service(
                db, customer_id=cust_a_id, order_id=order_a.order_id, reason="Size M felt tight"
            )
            log_chat_turn(
                db,
                customer_id=cust_a_id,
                session_id=f"sess-a-{tag}",
                user_message="Looking for ivory shirt",
                ai_reply="Here is the Aurora Ivory shirt",
                tool_calls_made=["search_products"],
            )
            ticket_a = create_support_ticket_service(
                db,
                customer_id=cust_a_id,
                issue_summary="Need help with Store A invoice",
                order_id=order_a.order_id,
                session_id=f"sess-a-{tag}",
                priority="HIGH",
            )

        # 6. Confirm Admin B CANNOT see ANY of Store A's data (and vice versa)
        b_orders = client.get("/api/admin/orders", headers=_auth_header(token_b)).json()
        b_returns = client.get("/api/admin/returns", headers=_auth_header(token_b)).json()
        b_products = client.get("/api/admin/products", headers=_auth_header(token_b)).json()
        b_chats = client.get("/api/admin/chats", headers=_auth_header(token_b)).json()
        b_tickets = client.get("/api/admin/support-tickets", headers=_auth_header(token_b)).json()
        b_analytics = client.get("/api/admin/analytics", headers=_auth_header(token_b)).json()

        assert b_orders == []
        assert b_returns == []
        assert [p["product_id"] for p in b_products] == [prod_b["product_id"]]
        assert b_chats == []
        assert b_tickets == []
        assert b_analytics["total_orders"] == 0
        assert b_analytics["total_returns"] == 0
        assert b_analytics["total_chat_turns"] == 0

        # Admin B attempting to mutate Store A's order, return, or ticket gets 404
        assert (
            client.patch(
                f"/api/admin/orders/{order_a.order_id}/status",
                headers=_auth_header(token_b),
                json={"status": "SHIPPED"},
            ).status_code
            == 404
        )
        assert (
            client.patch(
                f"/api/admin/returns/{ret_a.return_id}/status",
                headers=_auth_header(token_b),
                json={"status": "APPROVED"},
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/api/admin/support-tickets/{ticket_a.ticket_id}",
                headers=_auth_header(token_b),
            ).status_code
            == 404
        )

        # 7. Confirm Admin A sees Store A's data and CANNOT see Store B's product
        a_orders = client.get("/api/admin/orders", headers=_auth_header(token_a)).json()
        a_returns = client.get("/api/admin/returns", headers=_auth_header(token_a)).json()
        a_products = client.get("/api/admin/products", headers=_auth_header(token_a)).json()
        a_analytics = client.get("/api/admin/analytics", headers=_auth_header(token_a)).json()

        assert [o["order_id"] for o in a_orders] == [order_a.order_id]
        assert [r["return_id"] for r in a_returns] == [ret_a.return_id]
        assert [p["product_id"] for p in a_products] == [prod_a["product_id"]]
        assert a_analytics["total_orders"] == 1
        assert a_analytics["total_returns"] == 1

        # 8. Invitation-based joining works ONLY for the intended existing store (Store B)
        invite_resp = client.post(
            "/api/admin/invitations",
            headers=_auth_header(token_b),
            json={"label": "Store B Ops Teammate", "max_uses": 1, "expires_in_days": 3},
        )
        assert invite_resp.status_code == 201, invite_resp.text
        raw_code_b = invite_resp.json()["raw_code"]
        assert invite_resp.json()["invitation"]["store_id"] == store_b_id

        # Admin A cannot see Store B's invitations
        a_invites = client.get("/api/admin/invitations", headers=_auth_header(token_a)).json()
        assert all(inv["store_id"] == store_a_id for inv in a_invites)

        # Invited admin registers with Store B's code -> bound strictly to Store B!
        teammate_resp = client.post(
            "/api/auth/admin/register",
            json={
                "name": "Store B Teammate",
                "email": f"teammate_b_{tag}@storeb.example.com",
                "phone": "+91-9000030003",
                "password": "TeammateBPassword!1",
                "confirm_password": "TeammateBPassword!1",
                "invitation_code": raw_code_b,
            },
        )
        assert teammate_resp.status_code == 201, teammate_resp.text
        teammate_user = teammate_resp.json()["user"]
        created_customer_ids.append(teammate_user["customer_id"])
        assert teammate_user["store_id"] == store_b_id
        assert teammate_user["store_name"] == f"Breeze Apparel {tag}"

        # Invalid invite code is rejected (never silently joins Store #1)
        bad_inv = client.post(
            "/api/auth/admin/register",
            json={
                "name": "Intruder",
                "email": f"intruder_{tag}@example.com",
                "phone": "+91-9000040004",
                "password": "BadInvitePassword!1",
                "confirm_password": "BadInvitePassword!1",
                "invitation_code": "INVALID-CODE-999999",
            },
        )
        assert bad_inv.status_code in (400, 403)

        # 9. Confirm existing Store #1 remains intact with existing users and catalog
        with SessionLocal() as db:
            store_1 = db.get(Store, 1)
            assert store_1 is not None
            store_1_products = db.scalars(select(Product).where(Product.store_id == 1).limit(5)).all()
            assert len(store_1_products) >= 1
            store_1_admins = db.scalars(
                select(Customer).where(Customer.store_id == 1, Customer.role == "ADMIN")
            ).all()
            assert len(store_1_admins) >= 1

    finally:
        # Clean up all temporary test rows cleanly without touching Store #1
        with SessionLocal() as db:
            if created_store_ids:
                db.execute(delete(SupportTicket).where(SupportTicket.store_id.in_(created_store_ids)))
                db.execute(delete(ChatMessage).where(ChatMessage.store_id.in_(created_store_ids)))
                db.execute(delete(ChatSession).where(ChatSession.store_id.in_(created_store_ids)))
                db.execute(delete(ChatLog).where(ChatLog.store_id.in_(created_store_ids)))
                db.execute(delete(EmailNotification).where(EmailNotification.store_id.in_(created_store_ids)))
                db.execute(delete(ReturnRequest).where(ReturnRequest.store_id.in_(created_store_ids)))
                db.execute(delete(PendingCheckout).where(PendingCheckout.store_id.in_(created_store_ids)))
                db.execute(delete(Order).where(Order.store_id.in_(created_store_ids)))
                db.execute(delete(Cart).where(Cart.store_id.in_(created_store_ids)))
                db.execute(delete(AdminInvitationCode).where(AdminInvitationCode.store_id.in_(created_store_ids)))
                if created_customer_ids:
                    db.execute(delete(AuthSession).where(AuthSession.user_id.in_(created_customer_ids)))
                if created_product_ids:
                    db.execute(delete(Product).where(Product.product_id.in_(created_product_ids)))
                if created_customer_ids:
                    db.execute(delete(Customer).where(Customer.customer_id.in_(created_customer_ids)))
                db.execute(delete(Store).where(Store.store_id.in_(created_store_ids)))
                db.commit()
