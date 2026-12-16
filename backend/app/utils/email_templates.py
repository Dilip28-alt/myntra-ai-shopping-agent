"""
Phase 3: Responsive HTML + Plain-Text Email Templates & Signed Order Correlation Helpers.

Design & Security Rules:
- ZERO hardcoded customer email addresses anywhere.
- Every dynamic text field rendered into HTML is escaped via `html.escape()` to prevent
  HTML/script injection inside customer email clients.
- Every order-related email carries a tamper-resistant HMAC-SHA256 correlation tag
  (`MYN-<order_id>-<12-hex-sig>`) so Phase 4 inbound `RETURN` replies can verify
  both the order AND the customer before taking any action.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from backend.app.config import get_settings
from backend.app.models import Customer, Order, ReturnRequest

CORRELATION_TAG_PATTERN = re.compile(r"\bMYN-(\d+)-([0-9a-f]{12})\b", re.IGNORECASE)


@dataclass(frozen=True)
class RenderedEmail:
    subject: str
    text_body: str
    html_body: str
    correlation_tag: str | None = None
    reply_to: str | None = None


def build_order_correlation_tag(order_id: int, customer_id: int) -> str:
    """Create a deterministic HMAC-SHA256 correlation tag bound to (order_id, customer_id)."""
    secret = get_settings().jwt_secret_key.encode("utf-8")
    payload = f"myntra-order-ref:{order_id}:customer:{customer_id}".encode("utf-8")
    sig = hmac.new(secret, payload, hashlib.sha256).hexdigest()[:12]
    return f"MYN-{order_id}-{sig}"


def verify_order_correlation_tag(tag: str, order_id: int, customer_id: int) -> bool:
    """Verify a correlation tag matches the expected (order_id, customer_id) in constant time."""
    expected = build_order_correlation_tag(order_id, customer_id)
    return hmac.compare_digest(tag.strip().upper(), expected.upper())


def extract_correlation_tag(text: str) -> tuple[int, str] | None:
    """Extract (order_id, full_tag) from an email address, header, subject, or body."""
    match = CORRELATION_TAG_PATTERN.search(text or "")
    if not match:
        return None
    return int(match.group(1)), f"MYN-{match.group(1)}-{match.group(2).lower()}"


def build_order_reply_to(order_id: int, customer_id: int) -> str | None:
    """
    Build a per-order Reply-To address when `EMAIL_REPLY_TO_DOMAIN` is configured
    (e.g., `reply+MYN-42-a1b2c3d4e5f6@replies.yourdomain.com`).
    Falls back to configured SMTP_USER when using Gmail SMTP without a custom domain.
    """
    settings = get_settings()
    tag = build_order_correlation_tag(order_id, customer_id)
    if settings.email_reply_to_domain:
        domain = settings.email_reply_to_domain.strip().lstrip("@")
        return f"reply+{tag}@{domain}"
    if settings.smtp_user:
        return settings.smtp_user
    return None


def _format_inr(amount: Decimal | float | int) -> str:
    val = Decimal(str(amount))
    return f"₹{val:,.2f}"


def _format_dt(dt: datetime | None) -> str:
    if dt is None:
        dt = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.strftime("%d %b %Y, %I:%M %p UTC")


def _wrap_html_layout(*, title: str, preheader: str, badge: str, body_html: str, footer_note: str) -> str:
    """Wrap content in a clean, mobile-friendly Myntra-inspired email card."""
    safe_title = html.escape(title)
    safe_preheader = html.escape(preheader)
    safe_badge = html.escape(badge)
    safe_footer = html.escape(footer_note)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{safe_title}</title>
</head>
<body style="margin:0;padding:0;background-color:#f5f5f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#282c3f;">
  <div style="display:none;max-height:0;overflow:hidden;opacity:0;">{safe_preheader}</div>
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#f5f5f6;padding:24px 12px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:600px;background-color:#ffffff;border-radius:14px;overflow:hidden;border:1px solid #eaeaec;">
          <tr>
            <td style="background-color:#282c3f;padding:20px 24px;">
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0">
                <tr>
                  <td style="color:#ffffff;font-size:18px;font-weight:800;letter-spacing:0.3px;">
                    Myntra <span style="color:#ff3f6c;">AI</span> Shopping
                  </td>
                  <td align="right">
                    <span style="display:inline-block;background-color:#ff3f6c;color:#ffffff;font-size:11px;font-weight:700;padding:4px 10px;border-radius:999px;text-transform:uppercase;letter-spacing:0.5px;">
                      {safe_badge}
                    </span>
                  </td>
                </tr>
              </table>
            </td>
          </tr>
          <tr>
            <td style="padding:24px;">
              {body_html}
            </td>
          </tr>
          <tr>
            <td style="background-color:#fafafa;border-top:1px solid #eaeaec;padding:16px 24px;font-size:12px;color:#696b79;line-height:1.5;">
              {safe_footer}<br />
              <span style="color:#94969f;">This is an automated message from Myntra AI Shopping Assistant.</span>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def render_order_confirmation_email(order: Order, customer: Customer) -> RenderedEmail:
    """Render Order Confirmation with all required order, item, price, total, address & date details."""
    tag = build_order_correlation_tag(order.order_id, customer.customer_id)
    reply_to = build_order_reply_to(order.order_id, customer.customer_id)
    order_date = _format_dt(order.created_at)

    text_item_lines: list[str] = []
    html_item_rows: list[str] = []

    for item in order.items:
        brand = item.product.brand if item.product else ""
        pname = item.product.name if item.product else f"Product #{item.product_id}"
        full_name = f"{brand} {pname}".strip()
        unit_price = Decimal(item.price)
        line_total = unit_price * item.quantity

        text_item_lines.append(
            f"  - {full_name} | Size: {item.size} | Qty: {item.quantity} "
            f"| Price: {_format_inr(unit_price)} each | Subtotal: {_format_inr(line_total)}"
        )
        html_item_rows.append(
            "<tr>"
            f"<td style='padding:10px 8px;border-bottom:1px solid #f0f0f2;font-size:13px;font-weight:600;color:#282c3f;'>{html.escape(full_name)}</td>"
            f"<td style='padding:10px 8px;border-bottom:1px solid #f0f0f2;font-size:13px;color:#535766;text-align:center;'>{html.escape(str(item.size))}</td>"
            f"<td style='padding:10px 8px;border-bottom:1px solid #f0f0f2;font-size:13px;color:#535766;text-align:center;'>{item.quantity}</td>"
            f"<td style='padding:10px 8px;border-bottom:1px solid #f0f0f2;font-size:13px;color:#535766;text-align:right;'>{_format_inr(unit_price)}</td>"
            f"<td style='padding:10px 8px;border-bottom:1px solid #f0f0f2;font-size:13px;font-weight:700;color:#282c3f;text-align:right;'>{_format_inr(line_total)}</td>"
            "</tr>"
        )

    subject = f"Myntra AI Order Confirmed — Order #{order.order_id} [Ref: {tag}]"
    text_body = (
        f"Hi {customer.name},\n\n"
        f"Thank you for shopping with Myntra AI! Your order #{order.order_id} has been confirmed.\n\n"
        f"Order Details:\n"
        f"  Order ID: #{order.order_id}\n"
        f"  Order Date: {order_date}\n"
        f"  Order Status: {order.status}\n"
        f"  Reference: {tag}\n\n"
        f"Items Ordered:\n"
        + "\n".join(text_item_lines)
        + "\n\n"
        f"Total Amount: {_format_inr(order.total)}\n"
        f"Delivery Address: {order.delivery_address}\n\n"
        f"We will send you a shipping update as soon as your package leaves our warehouse.\n"
        f"Need to return after delivery? Simply reply RETURN to this email within 15 days of delivery.\n\n"
        f"— Myntra AI Shopping Assistant"
    )

    body_html = f"""
      <h1 style="margin:0 0 8px;font-size:20px;color:#282c3f;">Thank you, {html.escape(customer.name)}!</h1>
      <p style="margin:0 0 18px;font-size:14px;color:#535766;line-height:1.5;">
        Your order <strong>#{order.order_id}</strong> is confirmed and being prepared for dispatch.
      </p>

      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#fff5f7;border:1px solid #ffd6e0;border-radius:10px;padding:12px 14px;margin-bottom:18px;font-size:13px;">
        <tr>
          <td style="padding:3px 0;"><strong>Order ID:</strong> #{order.order_id}</td>
          <td style="padding:3px 0;" align="right"><strong>Status:</strong> {html.escape(order.status)}</td>
        </tr>
        <tr>
          <td style="padding:3px 0;"><strong>Order Date:</strong> {html.escape(order_date)}</td>
          <td style="padding:3px 0;" align="right"><strong>Ref:</strong> {html.escape(tag)}</td>
        </tr>
      </table>

      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;margin-bottom:16px;">
        <thead>
          <tr style="background-color:#f5f5f6;font-size:11px;text-transform:uppercase;color:#696b79;">
            <th style="padding:8px;text-align:left;">Product</th>
            <th style="padding:8px;text-align:center;">Size</th>
            <th style="padding:8px;text-align:center;">Qty</th>
            <th style="padding:8px;text-align:right;">Price</th>
            <th style="padding:8px;text-align:right;">Subtotal</th>
          </tr>
        </thead>
        <tbody>
          {''.join(html_item_rows)}
        </tbody>
      </table>

      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="margin-bottom:18px;">
        <tr>
          <td style="font-size:14px;font-weight:700;color:#282c3f;">Total Amount Paid</td>
          <td align="right" style="font-size:18px;font-weight:800;color:#ff3f6c;">{_format_inr(order.total)}</td>
        </tr>
      </table>

      <div style="background-color:#f5f5f6;border-radius:10px;padding:12px 14px;font-size:13px;line-height:1.5;">
        <strong style="color:#282c3f;">Delivery Address:</strong><br />
        <span style="color:#535766;">{html.escape(order.delivery_address)}</span>
      </div>
    """

    html_body = _wrap_html_layout(
        title=subject,
        preheader=f"Order #{order.order_id} confirmed for {_format_inr(order.total)}",
        badge="Order Confirmed",
        body_html=body_html,
        footer_note=f"Need a return after delivery? Reply RETURN to this email within 15 days of delivery (Ref: {tag}).",
    )

    return RenderedEmail(
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        correlation_tag=tag,
        reply_to=reply_to,
    )


def render_order_cancelled_email(order: Order, customer: Customer) -> RenderedEmail:
    """Render responsive Order Cancellation email when a customer or admin cancels an order."""
    tag = build_order_correlation_tag(order.order_id, customer.customer_id)
    cancelled_at = _format_dt(datetime.now(timezone.utc))
    item_lines = [
        f"  - {(item.product.brand + ' ') if item.product else ''}"
        f"{item.product.name if item.product else f'Product #{item.product_id}'} "
        f"(Size {item.size} x {item.quantity}) — {_format_inr(Decimal(item.price) * item.quantity)}"
        for item in order.items
    ]
    items_html = "".join(
        f"<li style='margin-bottom:4px;font-size:13px;color:#535766;'>{html.escape(line.strip('- '))}</li>"
        for line in item_lines
    )

    subject = f"Myntra AI Order Cancelled — Order #{order.order_id} [Ref: {tag}]"
    text_body = (
        f"Hi {customer.name},\n\n"
        f"Your Myntra order #{order.order_id} has been cancelled as requested.\n\n"
        f"Cancellation Details:\n"
        f"  Order ID: #{order.order_id}\n"
        f"  Order Status: CANCELLED\n"
        f"  Cancelled On: {cancelled_at}\n"
        f"  Order Total: {_format_inr(order.total)}\n\n"
        + ("Cancelled Items:\n" + "\n".join(item_lines) + "\n\n" if item_lines else "")
        + f"Any prepaid amount will be refunded to your original payment method within 3-5 business days.\n\n"
        f"— Myntra AI Shopping Assistant"
    )
    body_html = f"""
      <h1 style="margin:0 0 8px;font-size:20px;color:#282c3f;">Order #{order.order_id} Cancelled</h1>
      <p style="margin:0 0 16px;font-size:14px;color:#535766;line-height:1.5;">
        Hi {html.escape(customer.name)}, your Myntra order <strong>#{order.order_id}</strong>
        ({ _format_inr(order.total) }) has been cancelled on <strong>{html.escape(cancelled_at)}</strong>.
      </p>
      {f'<ul style="padding-left:18px;margin:0 0 16px;">{items_html}</ul>' if items_html else ''}
      <div style="background-color:#f5f5f6;border-radius:10px;padding:12px 14px;font-size:13px;color:#535766;">
        If you already paid for this order, your refund of <strong>{_format_inr(order.total)}</strong> will be
        processed automatically to your original payment method within 3–5 business days.
      </div>
    """
    html_body = _wrap_html_layout(
        title=subject,
        preheader=f"Order #{order.order_id} has been cancelled",
        badge="Order Cancelled",
        body_html=body_html,
        footer_note=f"Order #{order.order_id} • Ref: {tag}. We hope to serve you again soon!",
    )
    return RenderedEmail(
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        correlation_tag=tag,
    )


def render_shipping_or_delivery_email(
    order: Order,
    customer: Customer,
    *,
    carrier: str = "Myntra Express",
    tracking_code: str | None = None,
) -> RenderedEmail:
    """Render responsive Shipping Update (`SHIPPED`) or Delivery Update (`DELIVERED`) email."""
    tag = build_order_correlation_tag(order.order_id, customer.customer_id)
    reply_to = build_order_reply_to(order.order_id, customer.customer_id)
    code = tracking_code or f"MYN{order.order_id:06d}"
    is_delivered = order.status == "DELIVERED"

    item_summary_lines = [
        f"  - {(item.product.brand + ' ') if item.product else ''}"
        f"{item.product.name if item.product else f'Product #{item.product_id}'} "
        f"(Size {item.size} x {item.quantity})"
        for item in order.items
    ]
    items_html = "".join(
        f"<li style='margin-bottom:4px;font-size:13px;color:#535766;'>{html.escape(line.strip('- '))}</li>"
        for line in item_summary_lines
    )

    if is_delivered:
        delivered_str = _format_dt(order.delivered_at)
        subject = f"Your Myntra Order #{order.order_id} Has Been Delivered! [Ref: {tag}]"
        text_body = (
            f"Hi {customer.name},\n\n"
            f"Great news! Your order #{order.order_id} ({_format_inr(order.total)}) has been delivered.\n\n"
            f"Delivered On: {delivered_str}\n"
            f"Delivery Address: {order.delivery_address}\n"
            f"Reference: {tag}\n\n"
            + ("Items:\n" + "\n".join(item_summary_lines) + "\n\n" if item_summary_lines else "")
            + f"Need a return? You have 15 days from delivery. Simply reply RETURN to this email to start a return!\n\n"
            f"— Myntra AI Shopping Assistant"
        )
        body_html = f"""
          <h1 style="margin:0 0 8px;font-size:20px;color:#282c3f;">Delivered! Enjoy your order, {html.escape(customer.name)}</h1>
          <p style="margin:0 0 16px;font-size:14px;color:#535766;line-height:1.5;">
            Your Myntra order <strong>#{order.order_id}</strong> ({_format_inr(order.total)}) was delivered on
            <strong>{html.escape(delivered_str)}</strong>.
          </p>
          <div style="background-color:#f5f5f6;border-radius:10px;padding:12px 14px;font-size:13px;margin-bottom:16px;">
            <strong>Delivered To:</strong><br />
            <span style="color:#535766;">{html.escape(order.delivery_address)}</span>
          </div>
          {f'<ul style="padding-left:18px;margin:0 0 16px;">{items_html}</ul>' if items_html else ''}
          <div style="background-color:#fff5f7;border:1px solid #ffd6e0;border-radius:10px;padding:12px 14px;font-size:13px;color:#282c3f;">
            <strong>15-Day Easy Returns:</strong> Need to return this order? Simply reply <strong>RETURN</strong>
            to this email within 15 days of delivery (Ref: <code>{html.escape(tag)}</code>).
          </div>
        """
        badge = "Delivered"
        preheader = f"Order #{order.order_id} has been delivered!"
    else:
        subject = f"Shipping Update: Order #{order.order_id} is now {order.status} [Ref: {tag}]"
        text_body = (
            f"Hi {customer.name},\n\n"
            f"Your Myntra order #{order.order_id} is now {order.status}!\n\n"
            f"Carrier: {carrier}\n"
            f"Tracking ID: {code}\n"
            f"Order Total: {_format_inr(order.total)}\n"
            f"Delivery Address: {order.delivery_address}\n"
            f"Reference: {tag}\n\n"
            + ("Items:\n" + "\n".join(item_summary_lines) + "\n\n" if item_summary_lines else "")
            + f"We will notify you once your order is delivered.\n\n"
            f"— Myntra AI Shopping Assistant"
        )
        body_html = f"""
          <h1 style="margin:0 0 8px;font-size:20px;color:#282c3f;">Your order is on its way, {html.escape(customer.name)}!</h1>
          <p style="margin:0 0 16px;font-size:14px;color:#535766;line-height:1.5;">
            Order <strong>#{order.order_id}</strong> is now <strong>{html.escape(order.status)}</strong>.
          </p>
          <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#f5f5f6;border-radius:10px;padding:12px 14px;margin-bottom:16px;font-size:13px;">
            <tr><td style="padding:4px 0;"><strong>Carrier:</strong> {html.escape(carrier)}</td></tr>
            <tr><td style="padding:4px 0;"><strong>Tracking ID:</strong> <code>{html.escape(code)}</code></td></tr>
            <tr><td style="padding:4px 0;"><strong>Order Total:</strong> {_format_inr(order.total)}</td></tr>
            <tr><td style="padding:4px 0;"><strong>Delivery Address:</strong> {html.escape(order.delivery_address)}</td></tr>
          </table>
          {f'<ul style="padding-left:18px;margin:0 0 12px;">{items_html}</ul>' if items_html else ''}
        """
        badge = "Shipped"
        preheader = f"Order #{order.order_id} shipped via {carrier} (Tracking {code})"

    html_body = _wrap_html_layout(
        title=subject,
        preheader=preheader,
        badge=badge,
        body_html=body_html,
        footer_note=f"Order Reference: {tag}. Keep this reference in the subject if you reply.",
    )
    return RenderedEmail(
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        correlation_tag=tag,
        reply_to=reply_to,
    )


def render_return_reason_prompt_email(order: Order, customer: Customer) -> RenderedEmail:
    """
    Render Step 1 of the two-step inbound RETURN email workflow using the exact requested message.
    """
    tag = build_order_correlation_tag(order.order_id, customer.customer_id)
    reply_to = build_order_reply_to(order.order_id, customer.customer_id)
    subject = f"Return Request — Please Share Your Reason for Order #{order.order_id} [Ref: {tag}]"

    text_body = (
        f"Hello {customer.name},\n\n"
        f"We received your request to return order #{order.order_id}.\n"
        f"Please reply to this email with the reason for your return.\n\n"
        f"Thank you,\n"
        f"Myntra AI Shopping Assistant"
    )
    body_html = f"""
      <p style="margin:0 0 14px;font-size:14px;color:#282c3f;">Hello {html.escape(customer.name)},</p>
      <p style="margin:0 0 14px;font-size:14px;color:#535766;line-height:1.6;">
        We received your request to return order <strong>#{order.order_id}</strong>.<br />
        <strong>Please reply to this email with the reason for your return.</strong>
      </p>
      <p style="margin:0;font-size:14px;color:#282c3f;">
        Thank you,<br />
        Myntra AI Shopping Assistant
      </p>
    """
    html_body = _wrap_html_layout(
        title=subject,
        preheader=f"Reply with your return reason for Order #{order.order_id}",
        badge="Action Needed",
        body_html=body_html,
        footer_note=f"Keep [Ref: {tag}] in the subject when replying with your return reason.",
    )
    return RenderedEmail(
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        correlation_tag=tag,
        reply_to=reply_to,
    )


def render_return_confirmation_email(
    order: Order,
    customer: Customer,
    ret: ReturnRequest,
) -> RenderedEmail:
    """Render automated Return Confirmation email after a return request is created."""
    tag = build_order_correlation_tag(order.order_id, customer.customer_id)
    reply_to = build_order_reply_to(order.order_id, customer.customer_id)
    subject = f"Return Request #{ret.return_id} Received — Order #{order.order_id} [Ref: {tag}]"
    text_body = (
        f"Hi {customer.name},\n\n"
        f"Your return request (#{ret.return_id}) for Order #{order.order_id} has been registered.\n"
        f"Reason: {ret.reason}\n"
        f"Current Status: {ret.status}\n"
        f"Reference: {tag}\n\n"
        f"Our courier partner will contact you for pickup shortly.\n\n"
        f"— Myntra AI Shopping Assistant"
    )
    body_html = f"""
      <h1 style="margin:0 0 8px;font-size:20px;color:#282c3f;">Return Request Confirmed</h1>
      <p style="margin:0 0 16px;font-size:14px;color:#535766;line-height:1.5;">
        Hi {html.escape(customer.name)}, your return request <strong>#{ret.return_id}</strong> for
        Order <strong>#{order.order_id}</strong> has been registered.
      </p>
      <div style="background-color:#f5f5f6;border-radius:10px;padding:12px 14px;font-size:13px;line-height:1.6;">
        <strong>Status:</strong> {html.escape(ret.status)}<br />
        <strong>Reason:</strong> {html.escape(ret.reason)}<br />
        <strong>Refund Estimate:</strong> {_format_inr(order.total)}
      </div>
      <p style="margin:16px 0 0;font-size:13px;color:#535766;">
        Our courier partner will contact you for pickup shortly.
      </p>
    """
    html_body = _wrap_html_layout(
        title=subject,
        preheader=f"Return #{ret.return_id} registered for Order #{order.order_id}",
        badge="Return Registered",
        body_html=body_html,
        footer_note=f"Return #{ret.return_id} • Order #{order.order_id} • Ref: {tag}",
    )
    return RenderedEmail(
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        correlation_tag=tag,
        reply_to=reply_to,
    )


def render_return_rejected_email(
    *,
    customer: Customer,
    order_id: int,
    reason_message: str,
) -> RenderedEmail:
    """Render polite return policy rejection email without leaking private data."""
    subject = f"Return Request Update — Order #{order_id}"
    text_body = (
        f"Hi {customer.name},\n\n"
        f"We received your email return request for Order #{order_id}, however we could not "
        f"process it for the following reason:\n{reason_message}\n\n"
        f"If you need further help, reply to connect with our human support team.\n"
        f"— Myntra AI Shopping Assistant"
    )
    body_html = f"""
      <h1 style="margin:0 0 8px;font-size:20px;color:#282c3f;">Return Request Update</h1>
      <p style="margin:0 0 14px;font-size:14px;color:#535766;line-height:1.5;">
        Hi {html.escape(customer.name)}, we received your return request for Order <strong>#{order_id}</strong>,
        however it could not be processed:
      </p>
      <div style="background-color:#fff8e1;border:1px solid #ffe082;border-radius:10px;padding:12px 14px;font-size:13px;color:#5d4037;">
        {html.escape(reason_message)}
      </div>
      <p style="margin:14px 0 0;font-size:13px;color:#535766;">
        Need assistance? Open the Shopping Assistant chat and click <strong>Human Help</strong> to speak with a specialist.
      </p>
    """
    html_body = _wrap_html_layout(
        title=subject,
        preheader=f"Update regarding your return request for Order #{order_id}",
        badge="Return Update",
        body_html=body_html,
        footer_note="Myntra 15-Day Return Policy applies from the date of delivery.",
    )
    return RenderedEmail(subject=subject, text_body=text_body, html_body=html_body)


def render_support_handoff_email(
    *,
    customer: Customer,
    ticket_id: int,
    priority: str,
    issue_summary: str,
) -> RenderedEmail:
    """Render confirmation email when a customer's issue is escalated to human support."""
    subject = f"Human Support Ticket #{ticket_id} Opened"
    text_body = (
        f"Hi {customer.name},\n\n"
        f"We have escalated your request to our human support team (Ticket #{ticket_id}).\n"
        f"Priority: {priority}\n"
        f"Summary: {issue_summary}\n\n"
        f"A support specialist will follow up with you shortly.\n"
        f"— Myntra AI Customer Care"
    )
    body_html = f"""
      <h1 style="margin:0 0 8px;font-size:20px;color:#282c3f;">Support Ticket #{ticket_id} Opened</h1>
      <p style="margin:0 0 14px;font-size:14px;color:#535766;line-height:1.5;">
        Hi {html.escape(customer.name)}, our human support team has received your escalated request.
      </p>
      <div style="background-color:#f5f5f6;border-radius:10px;padding:12px 14px;font-size:13px;line-height:1.6;">
        <strong>Priority:</strong> {html.escape(priority)}<br />
        <strong>Summary:</strong> {html.escape(issue_summary)}
      </div>
    """
    html_body = _wrap_html_layout(
        title=subject,
        preheader=f"Support Ticket #{ticket_id} opened with {priority} priority",
        badge="Human Support",
        body_html=body_html,
        footer_note="A human specialist will reply directly in your Myntra AI chat.",
    )
    return RenderedEmail(subject=subject, text_body=text_body, html_body=html_body)


def render_back_in_stock_email(
    *,
    customer_name: str,
    store_name: str,
    product_name: str,
    brand: str,
    colour: str,
    size: str,
    price: Decimal,
    available_stock: int,
) -> RenderedEmail:
    """Render Back-in-Stock alert email when an out-of-stock variant is restocked."""
    full_name = f"{brand} {product_name}".strip()
    subject = f"Back in Stock: {full_name} (Size {size}) at {store_name}!"
    text_body = (
        f"Hi {customer_name},\n\n"
        f"Good news! The item you asked to be notified about is back in stock at {store_name}:\n\n"
        f"  Product: {full_name}\n"
        f"  Colour: {colour}\n"
        f"  Size: {size}\n"
        f"  Price: {_format_inr(price)}\n"
        f"  Available Stock: {available_stock} piece(s)\n\n"
        f"Open your shopping assistant chat now to add it to your cart before it sells out again!\n\n"
        f"— {store_name} AI Shopping Assistant"
    )
    body_html = f"""
      <h1 style="margin:0 0 8px;font-size:20px;color:#282c3f;">It's Back in Stock, {html.escape(customer_name)}!</h1>
      <p style="margin:0 0 16px;font-size:14px;color:#535766;line-height:1.5;">
        The size you subscribed for at <strong>{html.escape(store_name)}</strong> is available again.
      </p>
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#fff5f7;border:1px solid #ffd6e0;border-radius:10px;padding:14px;margin-bottom:16px;font-size:13px;">
        <tr><td style="padding:4px 0;"><strong>Product:</strong> {html.escape(full_name)}</td></tr>
        <tr><td style="padding:4px 0;"><strong>Colour / Size:</strong> {html.escape(colour)} • Size {html.escape(size)}</td></tr>
        <tr><td style="padding:4px 0;"><strong>Price:</strong> <span style="color:#ff3f6c;font-weight:700;">{_format_inr(price)}</span></td></tr>
        <tr><td style="padding:4px 0;"><strong>Live Stock:</strong> {available_stock} piece(s) ready to ship</td></tr>
      </table>
      <p style="margin:0;font-size:13px;color:#535766;">
        Log in to your AI Shopping Assistant to add <strong>{html.escape(full_name)} (Size {html.escape(size)})</strong> to your bag.
      </p>
    """
    html_body = _wrap_html_layout(
        title=subject,
        preheader=f"{full_name} in size {size} is back in stock ({available_stock} available)",
        badge="Back in Stock",
        body_html=body_html,
        footer_note=f"You received this one-time alert because you subscribed to back-in-stock notifications at {store_name}.",
    )
    return RenderedEmail(subject=subject, text_body=text_body, html_body=html_body)


def render_abandoned_cart_email(
    *,
    customer_name: str,
    store_name: str,
    items: list[dict],
    cart_total: Decimal,
) -> RenderedEmail:
    """Render Abandoned Cart reminder email listing live items still in the customer's cart."""
    subject = f"You left items in your cart at {store_name}!"
    text_lines: list[str] = []
    html_rows: list[str] = []
    for item in items:
        label = f"{item.get('brand', '')} {item.get('product_name', '')}".strip()
        size = str(item.get("size", ""))
        qty = int(item.get("quantity", 1))
        unit_price = Decimal(str(item.get("price", 0)))
        line_total = unit_price * qty
        text_lines.append(
            f"  - {label} | Size: {size} | Qty: {qty} | {_format_inr(line_total)}"
        )
        html_rows.append(
            "<tr>"
            f"<td style='padding:8px;border-bottom:1px solid #f0f0f2;font-size:13px;font-weight:600;color:#282c3f;'>{html.escape(label)}</td>"
            f"<td style='padding:8px;border-bottom:1px solid #f0f0f2;font-size:13px;color:#535766;text-align:center;'>{html.escape(size)}</td>"
            f"<td style='padding:8px;border-bottom:1px solid #f0f0f2;font-size:13px;color:#535766;text-align:center;'>{qty}</td>"
            f"<td style='padding:8px;border-bottom:1px solid #f0f0f2;font-size:13px;font-weight:700;color:#282c3f;text-align:right;'>{_format_inr(line_total)}</td>"
            "</tr>"
        )

    text_body = (
        f"Hi {customer_name},\n\n"
        f"You still have items waiting in your shopping bag at {store_name}:\n\n"
        + "\n".join(text_lines)
        + f"\n\nCart Total: {_format_inr(cart_total)}\n\n"
        f"Return to your AI Shopping Assistant anytime to complete your checkout before stock runs out!\n\n"
        f"— {store_name} AI Shopping Assistant"
    )
    body_html = f"""
      <h1 style="margin:0 0 8px;font-size:20px;color:#282c3f;">Still thinking it over, {html.escape(customer_name)}?</h1>
      <p style="margin:0 0 16px;font-size:14px;color:#535766;line-height:1.5;">
        Your shopping bag at <strong>{html.escape(store_name)}</strong> is still waiting for you:
      </p>
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;margin-bottom:16px;">
        <thead>
          <tr style="background-color:#f5f5f6;font-size:11px;text-transform:uppercase;color:#696b79;">
            <th style="padding:8px;text-align:left;">Product</th>
            <th style="padding:8px;text-align:center;">Size</th>
            <th style="padding:8px;text-align:center;">Qty</th>
            <th style="padding:8px;text-align:right;">Subtotal</th>
          </tr>
        </thead>
        <tbody>{''.join(html_rows)}</tbody>
      </table>
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="margin-bottom:14px;">
        <tr>
          <td style="font-size:14px;font-weight:700;color:#282c3f;">Cart Total</td>
          <td align="right" style="font-size:18px;font-weight:800;color:#ff3f6c;">{_format_inr(cart_total)}</td>
        </tr>
      </table>
      <p style="margin:0;font-size:13px;color:#535766;">
        Open your chat and say <strong>"checkout my cart"</strong> whenever you're ready!
      </p>
    """
    html_body = _wrap_html_layout(
        title=subject,
        preheader=f"Items worth {_format_inr(cart_total)} are still waiting in your cart",
        badge="Cart Reminder",
        body_html=body_html,
        footer_note=f"One-time cart reminder from {store_name}. We won't send another reminder for this cart.",
    )
    return RenderedEmail(subject=subject, text_body=text_body, html_body=html_body)


def render_weekly_store_report_email(
    *,
    store_name: str,
    admin_name: str,
    period_start: datetime,
    period_end: datetime,
    total_chats: int,
    ai_orders: int,
    total_returns: int,
    top_return_reasons: list[dict],
    human_handoffs: int,
    estimated_ai_cost_usd: Decimal,
    total_ai_tokens: int,
    cost_note: str,
) -> RenderedEmail:
    """Render clean HTML + text Weekly Store Performance & AI Cost Report for store owners."""
    start_str = _format_dt(period_start)
    end_str = _format_dt(period_end)
    subject = f"Weekly Store Report — {store_name} ({period_start.strftime('%d %b')} – {period_end.strftime('%d %b %Y')})"

    if top_return_reasons:
        reasons_text = "\n".join(
            f"  {idx + 1}. {r['reason']} ({r['count']} return{'s' if r['count'] != 1 else ''})"
            for idx, r in enumerate(top_return_reasons[:3])
        )
        reasons_html = "".join(
            f"<li style='margin-bottom:6px;font-size:13px;color:#282c3f;'>"
            f"<strong>{html.escape(str(r['reason']))}</strong> — {int(r['count'])} return(s)</li>"
            for r in top_return_reasons[:3]
        )
    else:
        reasons_text = "  No returns recorded during this period."
        reasons_html = "<li style='font-size:13px;color:#696b79;'>No returns recorded during this period.</li>"

    cost_display = f"${Decimal(str(estimated_ai_cost_usd)):.6f}"
    text_body = (
        f"Hi {admin_name},\n\n"
        f"Here is your Weekly Store Report for {store_name}\n"
        f"Reporting Period: {start_str} to {end_str}\n\n"
        f"Key Metrics:\n"
        f"  1. Total Customer Chats: {total_chats}\n"
        f"  2. Orders Placed Through AI: {ai_orders}\n"
        f"  3. Total Returns: {total_returns}\n"
        f"  4. Human Support Handoffs: {human_handoffs}\n"
        f"  5. Estimated AI Usage Cost: {cost_display} ({total_ai_tokens:,} tokens)\n\n"
        f"Top 3 Return Reasons:\n{reasons_text}\n\n"
        f"AI Cost Note: {cost_note}\n\n"
        f"— {store_name} Admin Analytics"
    )

    body_html = f"""
      <h1 style="margin:0 0 6px;font-size:20px;color:#282c3f;">Weekly Store Report</h1>
      <p style="margin:0 0 18px;font-size:13px;color:#696b79;">
        <strong>{html.escape(store_name)}</strong> • {html.escape(start_str)} – {html.escape(end_str)}
      </p>

      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:separate;border-spacing:8px;margin-bottom:18px;">
        <tr>
          <td style="background:#f5f5f6;border-radius:10px;padding:12px;width:50%;">
            <div style="font-size:11px;text-transform:uppercase;color:#696b79;font-weight:700;">Total Customer Chats</div>
            <div style="font-size:22px;font-weight:800;color:#282c3f;margin-top:4px;">{total_chats}</div>
          </td>
          <td style="background:#fff5f7;border:1px solid #ffd6e0;border-radius:10px;padding:12px;width:50%;">
            <div style="font-size:11px;text-transform:uppercase;color:#ff3f6c;font-weight:700;">Orders via AI Chat</div>
            <div style="font-size:22px;font-weight:800;color:#ff3f6c;margin-top:4px;">{ai_orders}</div>
          </td>
        </tr>
        <tr>
          <td style="background:#f5f5f6;border-radius:10px;padding:12px;">
            <div style="font-size:11px;text-transform:uppercase;color:#696b79;font-weight:700;">Total Returns</div>
            <div style="font-size:22px;font-weight:800;color:#282c3f;margin-top:4px;">{total_returns}</div>
          </td>
          <td style="background:#f5f5f6;border-radius:10px;padding:12px;">
            <div style="font-size:11px;text-transform:uppercase;color:#696b79;font-weight:700;">Human Handoffs</div>
            <div style="font-size:22px;font-weight:800;color:#282c3f;margin-top:4px;">{human_handoffs}</div>
          </td>
        </tr>
      </table>

      <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:14px;margin-bottom:16px;">
        <div style="font-size:12px;text-transform:uppercase;color:#64748b;font-weight:700;margin-bottom:4px;">Estimated AI Usage Cost</div>
        <div style="font-size:20px;font-weight:800;color:#0f172a;">{cost_display} <span style="font-size:12px;font-weight:600;color:#64748b;">({total_ai_tokens:,} tokens)</span></div>
        <div style="font-size:12px;color:#64748b;margin-top:4px;">{html.escape(cost_note)}</div>
      </div>

      <div style="background:#ffffff;border:1px solid #eaeaec;border-radius:10px;padding:14px;">
        <div style="font-size:13px;font-weight:700;color:#282c3f;margin-bottom:8px;">Top 3 Return Reasons</div>
        <ol style="margin:0;padding-left:18px;">{reasons_html}</ol>
      </div>
    """
    html_body = _wrap_html_layout(
        title=subject,
        preheader=f"{store_name}: {total_chats} chats, {ai_orders} AI orders, {total_returns} returns",
        badge="Weekly Report",
        body_html=body_html,
        footer_note=f"Metrics are calculated strictly from PostgreSQL records belonging to {store_name}.",
    )
    return RenderedEmail(subject=subject, text_body=text_body, html_body=html_body)
