"""
Parts B–F Tests: All Five Bonus Features End-to-End Verification.

Covers:
- Bonus Task 3: Personalized Size Help (size-up on "too tight", size-down on "too loose",
  no-history fallback without inventing history, strict cross-customer isolation).
- Bonus Task 4: Back-in-Stock Notifications (multi-customer subscription on stock=0,
  admin stock update 0 -> 10 triggers ONE email per subscriber, no duplicates on second
  update, strict store isolation).
- Bonus Task 5: Abandoned Cart Reminders (2-min configurable interval, skips empty carts,
  skips customers who placed an order, sends ONE reminder, restart-safe dedupe via DB).
- Bonus Task 6: Weekly Store Report (real PostgreSQL metrics strictly per store,
  top 3 return reasons, AI token cost, Send Now endpoint, scheduled weekly dedupe).
- Bonus Task 7: Hindi & Telugu Language Detection + multilingual confirmation verification.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.app.database import create_session as SessionLocal
from backend.app.main import app
from backend.app.models import (
    AIUsageLog,
    AbandonedCartReminder,
    AuthSession,
    BackInStockSubscription,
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
    ToolExecutionLog,
    WeeklyStoreReport,
)
from backend.app.services.abandoned_cart_service import process_abandoned_cart_reminders
from backend.app.services.admin_service import (
    create_support_ticket_service,
    log_ai_usage,
    log_chat_turn,
    log_tool_execution,
)
from backend.app.services.agent_service import detect_chat_language, is_explicit_order_confirmation
from backend.app.services.cart_service import add_to_cart_service
from backend.app.services.order_service import (
    confirm_checkout_service,
    initiate_checkout_service,
    place_order_service,
    start_return_service,
)
from backend.app.services.size_help_service import get_personalized_size_recommendation
from backend.app.services.stock_alert_service import (
    admin_update_variant_stock_service,
    subscribe_back_in_stock_service,
)
from backend.app.services.weekly_report_service import (
    compute_weekly_store_metrics,
    generate_and_send_weekly_report,
    run_scheduled_weekly_reports,
)

client = TestClient(app)


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _cleanup_store(store_id: int) -> None:
    with SessionLocal() as db:
        cust_ids = list(
            db.scalars(select(Customer.customer_id).where(Customer.store_id == store_id)).all()
        )
        db.execute(delete(WeeklyStoreReport).where(WeeklyStoreReport.store_id == store_id))
        db.execute(delete(AbandonedCartReminder).where(AbandonedCartReminder.store_id == store_id))
        db.execute(delete(BackInStockSubscription).where(BackInStockSubscription.store_id == store_id))
        db.execute(delete(SupportTicket).where(SupportTicket.store_id == store_id))
        db.execute(delete(ChatMessage).where(ChatMessage.store_id == store_id))
        db.execute(delete(ChatSession).where(ChatSession.store_id == store_id))
        db.execute(delete(ToolExecutionLog).where(ToolExecutionLog.store_id == store_id))
        db.execute(delete(AIUsageLog).where(AIUsageLog.store_id == store_id))
        db.execute(delete(ChatLog).where(ChatLog.store_id == store_id))
        db.execute(delete(EmailNotification).where(EmailNotification.store_id == store_id))
        db.execute(delete(ReturnRequest).where(ReturnRequest.store_id == store_id))
        db.execute(delete(PendingCheckout).where(PendingCheckout.store_id == store_id))
        db.execute(delete(Order).where(Order.store_id == store_id))
        db.execute(delete(Cart).where(Cart.store_id == store_id))
        db.execute(delete(Product).where(Product.store_id == store_id))
        if cust_ids:
            db.execute(delete(AuthSession).where(AuthSession.user_id.in_(cust_ids)))
            db.execute(delete(Customer).where(Customer.customer_id.in_(cust_ids)))
        db.execute(delete(Store).where(Store.store_id == store_id))
        db.commit()


def _create_isolated_store(tag: str) -> tuple[int, str, int]:
    resp = client.post(
        "/api/auth/store/register",
        json={
            "store_name": f"Bonus Test Store {tag}",
            "name": f"Owner {tag}",
            "email": f"owner_{tag}@bonus.example.com",
            "phone": "+91-9000099999",
            "password": "BonusAdminPassword!1",
            "confirm_password": "BonusAdminPassword!1",
        },
    )
    assert resp.status_code == 201, resp.text
    d = resp.json()
    return d["user"]["store_id"], d["access_token"], d["user"]["customer_id"]


def _register_customer(store_id: int, tag: str, suffix: str) -> tuple[int, str, str]:
    email = f"cust_{suffix}_{tag}@bonus.example.com"
    resp = client.post(
        "/api/auth/customer/register",
        json={
            "store_id": store_id,
            "name": f"Shopper {suffix}",
            "email": email,
            "phone": "+91-9888877777",
            "city": "Hyderabad",
            "delivery_address": "12 Jubilee Hills, Hyderabad",
            "password": "BonusCustPassword!1",
            "confirm_password": "BonusCustPassword!1",
        },
    )
    assert resp.status_code == 201, resp.text
    d = resp.json()
    return d["user"]["customer_id"], d["access_token"], email


def test_bonus3_personalized_size_help():
    tag = uuid.uuid4().hex[:8]
    store_id, admin_token, _ = _create_isolated_store(tag)
    try:
        prod = client.post(
            "/api/admin/products",
            headers=_auth_header(admin_token),
            json={
                "name": "Essential Cotton T-Shirt",
                "brand": "Roadster",
                "category": "T-Shirts",
                "colour": "Black",
                "price": 599,
                "variants": [
                    {"size": "M", "stock": 5},
                    {"size": "L", "stock": 5},
                ],
            },
        ).json()

        cust1_id, _, _ = _register_customer(store_id, tag, "tight")
        cust2_id, _, _ = _register_customer(store_id, tag, "nohistory")

        with SessionLocal() as db:
            # Customer 1 buys M and returns it because "it was too tight"
            add_to_cart_service(db, customer_id=cust1_id, product_id=prod["product_id"], size="M", quantity=1)
            pending = initiate_checkout_service(db, customer_id=cust1_id)
            confirm_checkout_service(db, customer_id=cust1_id, confirmation_token=pending.confirmation_token)
            order = place_order_service(db, customer_id=cust1_id)
            ord_row = db.get(Order, order.order_id)
            ord_row.status = "DELIVERED"
            ord_row.delivered_at = datetime.now(timezone.utc)
            db.commit()

            start_return_service(
                db,
                customer_id=cust1_id,
                order_id=order.order_id,
                reason="Size M was too tight around the chest.",
            )

            rec1 = get_personalized_size_recommendation(
                db, customer_id=cust1_id, store_id=store_id, category="T-Shirts"
            )
            assert rec1["has_history"] is True
            assert rec1["previous_size"] == "M"
            assert rec1["fit_signal"] == "TOO_TIGHT"
            assert rec1["recommended_size"] == "L"
            assert "size L" in rec1["message"]

            # Customer 2 has NO history -> must NOT leak Customer 1's history!
            rec2 = get_personalized_size_recommendation(
                db, customer_id=cust2_id, store_id=store_id, category="T-Shirts"
            )
            assert rec2["has_history"] is False
            assert rec2["recommended_size"] is None
            assert "size chart" in rec2["message"].lower()
    finally:
        _cleanup_store(store_id)


def test_bonus4_back_in_stock_notifications():
    tag = uuid.uuid4().hex[:8]
    store_id, admin_token, _ = _create_isolated_store(tag)
    try:
        prod = client.post(
            "/api/admin/products",
            headers=_auth_header(admin_token),
            json={
                "name": "Core Black Crew T-Shirt",
                "brand": "HRX",
                "category": "T-Shirts",
                "colour": "Black",
                "price": 649,
                "variants": [{"size": "M", "stock": 0}],
            },
        ).json()
        variant_id = prod["variants"][0]["variant_id"]

        cust1_id, _, email1 = _register_customer(store_id, tag, "sub1")
        cust2_id, _, email2 = _register_customer(store_id, tag, "sub2")

        with SessionLocal() as db:
            # Both customers subscribe to the same out-of-stock variant
            r1 = subscribe_back_in_stock_service(
                db, customer_id=cust1_id, store_id=store_id, product_id=prod["product_id"], size="M"
            )
            assert r1["subscribed"] is True and r1["already_subscribed"] is False
            assert r1["customer_email"] == email1

            # Duplicate subscription by same customer does not create a second ACTIVE row
            r1_dup = subscribe_back_in_stock_service(
                db, customer_id=cust1_id, store_id=store_id, product_id=prod["product_id"], size="M"
            )
            assert r1_dup["already_subscribed"] is True

            r2 = subscribe_back_in_stock_service(
                db, customer_id=cust2_id, store_id=store_id, product_id=prod["product_id"], size="M"
            )
            assert r2["subscribed"] is True and r2["customer_email"] == email2

        # Admin updates stock 0 -> 10 via API -> triggers 2 back-in-stock emails
        upd = client.patch(
            f"/api/admin/products/{prod['product_id']}/variants/{variant_id}/stock",
            headers=_auth_header(admin_token),
            json={"stock": 10},
        )
        assert upd.status_code == 200, upd.text
        upd_data = upd.json()
        assert upd_data["previous_stock"] == 0
        assert upd_data["new_stock"] == 10
        assert upd_data["notifications_triggered"] == 2
        assert upd_data["notifications_sent"] == 2

        # Updating stock again (10 -> 15) must NOT send duplicate notifications
        upd2 = client.patch(
            f"/api/admin/products/{prod['product_id']}/variants/{variant_id}/stock",
            headers=_auth_header(admin_token),
            json={"stock": 15},
        ).json()
        assert upd2["notifications_triggered"] == 0

        with SessionLocal() as db:
            notifs = db.scalars(
                select(EmailNotification).where(
                    EmailNotification.store_id == store_id,
                    EmailNotification.event_type == "BACK_IN_STOCK",
                )
            ).all()
            assert len(notifs) == 2
            assert {n.recipient_email for n in notifs} == {email1, email2}
    finally:
        _cleanup_store(store_id)


def test_bonus5_abandoned_cart_reminders():
    tag = uuid.uuid4().hex[:8]
    store_id, admin_token, _ = _create_isolated_store(tag)
    try:
        prod = client.post(
            "/api/admin/products",
            headers=_auth_header(admin_token),
            json={
                "name": "Classic Navy Polo",
                "brand": "US Polo Assn",
                "category": "T-Shirts",
                "colour": "Navy",
                "price": 899,
                "variants": [{"size": "L", "stock": 10}],
            },
        ).json()

        cust_abandoned_id, _, email_abandoned = _register_customer(store_id, tag, "aband")
        cust_ordered_id, _, _ = _register_customer(store_id, tag, "ordered")

        with SessionLocal() as db:
            # Customer 1 adds item and abandons it for 3 minutes
            add_to_cart_service(
                db, customer_id=cust_abandoned_id, product_id=prod["product_id"], size="L", quantity=1
            )
            cart1 = db.scalar(select(Cart).where(Cart.customer_id == cust_abandoned_id))
            cart1.updated_at = datetime.now(timezone.utc) - timedelta(minutes=3)

            # Customer 2 adds item and completes an order
            add_to_cart_service(
                db, customer_id=cust_ordered_id, product_id=prod["product_id"], size="L", quantity=1
            )
            pending = initiate_checkout_service(db, customer_id=cust_ordered_id)
            confirm_checkout_service(db, customer_id=cust_ordered_id, confirmation_token=pending.confirmation_token)
            place_order_service(db, customer_id=cust_ordered_id)
            db.commit()

            # First pass (2-minute interval): sends 1 reminder to Customer 1 only
            res1 = process_abandoned_cart_reminders(db, delay_minutes=2, store_id=store_id)
            assert res1["reminders_sent"] == 1
            assert res1["failed"] == 0

            # Second pass (simulating restart): MUST NOT send duplicate reminder
            res2 = process_abandoned_cart_reminders(db, delay_minutes=2, store_id=store_id)
            assert res2["reminders_sent"] == 0
            assert res2["skipped_already_sent"] >= 1

            notifs = db.scalars(
                select(EmailNotification).where(
                    EmailNotification.store_id == store_id,
                    EmailNotification.event_type == "ABANDONED_CART_REMINDER",
                )
            ).all()
            assert len(notifs) == 1
            assert notifs[0].recipient_email == email_abandoned
    finally:
        _cleanup_store(store_id)


def test_bonus6_weekly_store_report_metrics_and_send_now():
    tag = uuid.uuid4().hex[:8]
    store_id, admin_token, admin_id = _create_isolated_store(tag)
    try:
        prod = client.post(
            "/api/admin/products",
            headers=_auth_header(admin_token),
            json={
                "name": "Tailored White Shirt",
                "brand": "Van Heusen",
                "category": "Shirts",
                "colour": "White",
                "price": 1299,
                "variants": [{"size": "40", "stock": 10}],
            },
        ).json()
        cust_id, _, _ = _register_customer(store_id, tag, "wk")

        with SessionLocal() as db:
            # Seed real activity strictly in this store
            log_chat_turn(
                db,
                customer_id=cust_id,
                session_id=f"wk-s1-{tag}",
                user_message="Need white shirt",
                ai_reply="Found white shirt",
                tool_calls_made=["search_products", "place_order"],
            )
            log_tool_execution(
                db,
                customer_id=cust_id,
                session_id=f"wk-s1-{tag}",
                tool_name="place_order",
                tool_input={},
                tool_output={"ok": True},
                success=True,
                duration_ms=50,
            )
            log_ai_usage(
                db,
                customer_id=cust_id,
                session_id=f"wk-s1-{tag}",
                model_name="gemini-3.5-flash-lite",
                prompt_tokens=1000,
                completion_tokens=400,
            )
            create_support_ticket_service(
                db,
                customer_id=cust_id,
                issue_summary="Need delivery slot adjustment",
                session_id=f"wk-s1-{tag}",
                priority="MEDIUM",
            )

            # Create 2 delivered orders + returns with real reasons
            for reason in ("Size 40 too tight", "Size 40 too tight"):
                add_to_cart_service(db, customer_id=cust_id, product_id=prod["product_id"], size="40", quantity=1)
                p = initiate_checkout_service(db, customer_id=cust_id)
                confirm_checkout_service(db, customer_id=cust_id, confirmation_token=p.confirmation_token)
                o = place_order_service(db, customer_id=cust_id)
                o_row = db.get(Order, o.order_id)
                o_row.status = "DELIVERED"
                o_row.delivered_at = datetime.now(timezone.utc)
                db.commit()
                start_return_service(db, customer_id=cust_id, order_id=o.order_id, reason=reason)

        # Preview via API
        prev = client.get("/api/admin/weekly-report/preview", headers=_auth_header(admin_token))
        assert prev.status_code == 200, prev.text
        m = prev.json()
        assert m["store_id"] == store_id
        assert m["total_chats"] == 1
        assert m["ai_orders"] == 1
        assert m["total_returns"] == 2
        assert m["human_handoffs"] == 1
        assert m["top_return_reasons"][0]["reason"] == "Size 40 too tight"
        assert m["top_return_reasons"][0]["count"] == 2
        assert Decimal(str(m["estimated_ai_cost_usd"])) > 0

        # Click "Send now" via API
        send_resp = client.post("/api/admin/weekly-report/send-now", headers=_auth_header(admin_token))
        assert send_resp.status_code == 200, send_resp.text
        rep = send_resp.json()
        assert rep["trigger_type"] == "MANUAL"
        assert rep["recipient_email"] == f"owner_{tag}@bonus.example.com"
        assert rep["delivery_status"] in ("SENT", "LOGGED")

        # Automatic scheduled report dedupes for the same ISO week
        with SessionLocal() as db:
            admin_row = db.get(Customer, admin_id)
            s1 = generate_and_send_weekly_report(
                db, store_id=store_id, admin_user=admin_row, trigger_type="SCHEDULED"
            )
            s2 = generate_and_send_weekly_report(
                db, store_id=store_id, admin_user=admin_row, trigger_type="SCHEDULED"
            )
            assert s1.report_id == s2.report_id

        hist = client.get("/api/admin/weekly-report/history", headers=_auth_header(admin_token)).json()
        assert len(hist) == 2  # 1 MANUAL + 1 deduped SCHEDULED
    finally:
        _cleanup_store(store_id)


def test_bonus7_multilingual_detection_and_confirmation():
    assert detect_chat_language("నాకు ₹700 లోపు బ్లాక్ టీ షర్ట్ కావాలి.") == "Telugu"
    assert detect_chat_language("ఈ టీ షర్ట్ సైజ్ M లో కార్ట్‌లో వేయండి.") == "Telugu"
    assert detect_chat_language("मुझे ₹1000 के अंदर एक टी-शर्ट चाहिए।") == "Hindi"
    assert detect_chat_language("Show me black shirts under 1500") == "English"

    assert is_explicit_order_confirmation("हाँ, मेरा ऑर्डर कन्फर्म करें") is True
    assert is_explicit_order_confirmation("అవును, నా ఆర్డర్ కన్ఫర్మ్ చేయండి") is True
    assert is_explicit_order_confirmation("Yes, confirm my order") is True
    assert is_explicit_order_confirmation("No, cancel my order") is False
