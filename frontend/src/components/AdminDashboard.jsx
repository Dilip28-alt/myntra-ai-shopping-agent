import React, { useEffect, useState } from 'react';
import {
  Ban,
  BarChart3,
  Bell,
  Boxes,
  CheckCircle2,
  Copy,
  FileBarChart2,
  Headphones,
  KeyRound,
  Mail,
  MessageSquare,
  Package,
  Plus,
  RefreshCw,
  RotateCcw,
  Send,
  Shield,
  Store,
  Wrench,
} from 'lucide-react';
import { api, formatINR } from '../api/client';

const ORDER_STATUSES = ['PLACED', 'CONFIRMED', 'SHIPPED', 'DELIVERED', 'CANCELLED', 'RETURNED'];
const RETURN_STATUSES = ['REQUESTED', 'APPROVED', 'PICKED_UP', 'REFUNDED', 'REJECTED'];
const TICKET_STATUSES = ['OPEN', 'IN_PROGRESS', 'RESOLVED'];

export default function AdminDashboard({ user, onError }) {
  const [section, setSection] = useState('orders'); // orders | returns | inventory | weekly_report | chats | tools | analytics | support | emails | invites
  const [loading, setLoading] = useState(false);
  const [toast, setToast] = useState(null);

  const [analytics, setAnalytics] = useState(null);
  const [dailyAnalytics, setDailyAnalytics] = useState(null);
  const [toolLogs, setToolLogs] = useState([]);
  const [orders, setOrders] = useState([]);
  const [statusFilter, setStatusFilter] = useState('');
  const [returns, setReturns] = useState([]);
  const [chats, setChats] = useState([]);
  const [tickets, setTickets] = useState([]);
  const [emails, setEmails] = useState([]);
  const [returnConvs, setReturnConvs] = useState([]);
  const [syncingInbox, setSyncingInbox] = useState(false);
  const [invitations, setInvitations] = useState([]);
  const [newInviteLabel, setNewInviteLabel] = useState('Team Admin Invite');
  const [newInviteUses, setNewInviteUses] = useState(1);
  const [freshInviteCode, setFreshInviteCode] = useState(null);

  // Bonus Task 4: Inventory & Back-in-Stock Alerts
  const [products, setProducts] = useState([]);
  const [stockAlerts, setStockAlerts] = useState([]);
  const [stockDrafts, setStockDrafts] = useState({});
  const [savingVariantId, setSavingVariantId] = useState(null);
  const [newProductForm, setNewProductForm] = useState({
    name: '',
    brand: '',
    category: 'T-Shirts',
    colour: 'Black',
    price: '799',
    size: 'M',
    stock: '10',
  });
  const [creatingProduct, setCreatingProduct] = useState(false);

  // Bonus Task 5 & 6: Weekly Store Report & Abandoned Carts
  const [weeklyPreview, setWeeklyPreview] = useState(null);
  const [weeklyHistory, setWeeklyHistory] = useState([]);
  const [sendingWeekly, setSendingWeekly] = useState(false);
  const [weeklyFeedback, setWeeklyFeedback] = useState(null);
  const [runningAbandoned, setRunningAbandoned] = useState(false);

  const [ticketEdits, setTicketEdits] = useState({});
  const [expandedTicketId, setExpandedTicketId] = useState(null);
  const [ticketDetails, setTicketDetails] = useState({});
  const [replyDrafts, setReplyDrafts] = useState({});
  const [replySendingId, setReplySendingId] = useState(null);

  async function loadDashboard() {
    setLoading(true);
    try {
      const [
        ana,
        daily,
        tlogs,
        ord,
        ret,
        cht,
        tkt,
        eml,
        inv,
        convs,
        prods,
        alerts,
        wPreview,
        wHistory,
      ] = await Promise.all([
        api.admin.getAnalytics(),
        api.admin.getDailyAnalytics(14).catch(() => null),
        api.admin.getToolLogs().catch(() => []),
        api.admin.getOrders(statusFilter),
        api.admin.getReturns(),
        api.admin.getChats(),
        api.admin.getSupportTickets(),
        api.admin.getNotifications(),
        api.admin.getInvitations(),
        api.admin.getReturnConversations().catch(() => []),
        api.admin.getProducts().catch(() => []),
        api.admin.getStockAlerts().catch(() => []),
        api.admin.getWeeklyReportPreview(7).catch(() => null),
        api.admin.getWeeklyReportHistory().catch(() => []),
      ]);
      setAnalytics(ana);
      setDailyAnalytics(daily);
      setToolLogs(tlogs);
      setOrders(ord);
      setReturns(ret);
      setChats(cht);
      setTickets(tkt);
      setEmails(eml);
      setInvitations(inv);
      setReturnConvs(convs);
      setProducts(prods);
      setStockAlerts(alerts);
      setWeeklyPreview(wPreview);
      setWeeklyHistory(wHistory);
    } catch (err) {
      onError?.(`Admin load failed: ${err.message}`);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadDashboard();
  }, [statusFilter]);

  function showToast(msg) {
    setToast(msg);
    setTimeout(() => setToast(null), 4000);
  }

  async function handleOrderStatusChange(orderId, newStatus) {
    try {
      await api.admin.updateOrderStatus(orderId, newStatus);
      showToast(
        newStatus === 'SHIPPED' || newStatus === 'DELIVERED'
          ? `Order #${orderId} updated to ${newStatus} & automated email triggered!`
          : `Order #${orderId} updated to ${newStatus}.`
      );
      await loadDashboard();
    } catch (err) {
      onError?.(err.message);
    }
  }

  async function handleReturnStatusChange(returnId, newStatus) {
    try {
      await api.admin.updateReturnStatus(returnId, newStatus);
      showToast(`Return #${returnId} updated to ${newStatus}.`);
      await loadDashboard();
    } catch (err) {
      onError?.(err.message);
    }
  }

  async function handleSaveTicket(ticket) {
    const draft = ticketEdits[ticket.ticket_id] || {};
    try {
      await api.admin.updateSupportTicket(ticket.ticket_id, {
        status: draft.status ?? ticket.status,
        assigned_agent: draft.assigned_agent ?? ticket.assigned_agent ?? 'Support Specialist',
        resolution_notes: draft.resolution_notes ?? ticket.resolution_notes ?? '',
      });
      showToast(`Support Ticket #${ticket.ticket_id} updated.`);
      await loadDashboard();
    } catch (err) {
      onError?.(err.message);
    }
  }

  async function handleToggleTicketChat(ticketId) {
    if (expandedTicketId === ticketId) {
      setExpandedTicketId(null);
      return;
    }
    setExpandedTicketId(ticketId);
    try {
      const detail = await api.admin.getSupportTicketDetail(ticketId);
      setTicketDetails((prev) => ({ ...prev, [ticketId]: detail }));
    } catch (err) {
      onError?.(err.message);
    }
  }

  async function handleSendTicketReply(ticketId, resolveTicket = false) {
    const text = (replyDrafts[ticketId] || '').trim();
    if (!text) return;
    setReplySendingId(ticketId);
    try {
      await api.admin.replySupportTicket(ticketId, text, resolveTicket);
      setReplyDrafts((prev) => ({ ...prev, [ticketId]: '' }));
      const detail = await api.admin.getSupportTicketDetail(ticketId);
      setTicketDetails((prev) => ({ ...prev, [ticketId]: detail }));
      showToast(
        resolveTicket
          ? `Reply sent to customer & Ticket #${ticketId} marked RESOLVED!`
          : `Live reply sent directly to customer's chat (Ticket #${ticketId})!`
      );
      await loadDashboard();
    } catch (err) {
      onError?.(err.message);
    } finally {
      setReplySendingId(null);
    }
  }

  async function handleCreateInvitation(e) {
    e.preventDefault();
    try {
      const created = await api.admin.createInvitation({
        label: newInviteLabel.trim() || 'Admin Invitation',
        max_uses: Number(newInviteUses) || 1,
        expires_in_days: 7,
      });
      setFreshInviteCode(created.raw_code);
      showToast('New admin invitation code generated! Copy it now.');
      await loadDashboard();
    } catch (err) {
      onError?.(err.message);
    }
  }

  async function handleRevokeInvitation(inviteId) {
    try {
      await api.admin.revokeInvitation(inviteId);
      showToast(`Invitation #${inviteId} revoked.`);
      await loadDashboard();
    } catch (err) {
      onError?.(err.message);
    }
  }

  async function handleRetryEmail(notificationId) {
    try {
      const updated = await api.admin.retryNotification(notificationId);
      showToast(
        updated.delivery_status === 'SENT'
          ? `Email #${notificationId} delivered successfully via ${updated.provider}!`
          : `Email #${notificationId} retry status: ${updated.delivery_status} (${updated.provider}).`
      );
      await loadDashboard();
    } catch (err) {
      onError?.(err.message);
    }
  }

  async function handleSyncGmailReplies() {
    setSyncingInbox(true);
    try {
      const res = await api.admin.syncGmailReplies();
      showToast(res.detail || `Synced Gmail inbox (${res.processed || 0} replies processed).`);
      await loadDashboard();
    } catch (err) {
      onError?.(err.message);
    } finally {
      setSyncingInbox(false);
    }
  }

  async function handleUpdateVariantStock(productId, variantId, currentStock) {
    const rawVal = stockDrafts[variantId] ?? String(currentStock);
    const parsed = Number(rawVal);
    if (Number.isNaN(parsed) || parsed < 0) {
      onError?.('Stock must be a non-negative integer.');
      return;
    }
    setSavingVariantId(variantId);
    try {
      const res = await api.admin.updateVariantStock(productId, variantId, parsed);
      const alertMsg =
        res.notifications_triggered > 0
          ? ` Triggered ${res.notifications_sent}/${res.notifications_triggered} back-in-stock email(s)!`
          : '';
      showToast(
        `Stock updated (${res.previous_stock} → ${res.new_stock}) for Size ${res.size}.${alertMsg}`
      );
      await loadDashboard();
    } catch (err) {
      onError?.(err.message);
    } finally {
      setSavingVariantId(null);
    }
  }

  async function handleCreateProduct(e) {
    e.preventDefault();
    setCreatingProduct(true);
    try {
      await api.admin.createProduct({
        name: newProductForm.name.trim(),
        brand: newProductForm.brand.trim(),
        category: newProductForm.category.trim(),
        colour: newProductForm.colour.trim(),
        price: Number(newProductForm.price),
        description: `${newProductForm.brand.trim()} ${newProductForm.name.trim()}`,
        variants: [
          {
            size: newProductForm.size.trim(),
            stock: Number(newProductForm.stock),
          },
        ],
      });
      setNewProductForm({
        name: '',
        brand: '',
        category: 'T-Shirts',
        colour: 'Black',
        price: '799',
        size: 'M',
        stock: '10',
      });
      showToast('New product added to your store catalog!');
      await loadDashboard();
    } catch (err) {
      onError?.(err.message);
    } finally {
      setCreatingProduct(false);
    }
  }

  async function handleSendWeeklyReportNow() {
    setSendingWeekly(true);
    setWeeklyFeedback(null);
    try {
      const report = await api.admin.sendWeeklyReportNow(7);
      if (report.delivery_status === 'SENT' || report.delivery_status === 'LOGGED') {
        setWeeklyFeedback({
          ok: true,
          message: `Weekly report #${report.report_id} (${report.period_key}) delivered (${report.delivery_status}) to ${report.recipient_email}!`,
        });
        showToast(`Weekly store report sent to ${report.recipient_email}!`);
      } else {
        setWeeklyFeedback({
          ok: false,
          message: `Weekly report generated (#${report.report_id}), but email failed: ${report.error_message || report.delivery_status}`,
        });
      }
      await loadDashboard();
    } catch (err) {
      setWeeklyFeedback({
        ok: false,
        message: `Failed to send weekly report: ${err.message}`,
      });
    } finally {
      setSendingWeekly(false);
    }
  }

  async function handleRunAbandonedCarts() {
    setRunningAbandoned(true);
    try {
      const res = await api.admin.runAbandonedCarts();
      showToast(
        `Abandoned cart scan (${res.delay_minutes}m): checked ${res.carts_checked}, sent ${res.reminders_sent} reminder(s).`
      );
      await loadDashboard();
    } catch (err) {
      onError?.(err.message);
    } finally {
      setRunningAbandoned(false);
    }
  }

  return (
    <div className="mx-auto w-full max-w-7xl space-y-5 p-4 sm:px-6">
      {/* Header Bar */}
      <div className="flex flex-col justify-between gap-3 rounded-2xl border border-myntra-border bg-white p-4 shadow-sm sm:flex-row sm:items-center">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-myntra-ink text-white">
            <Store className="h-5 w-5" />
          </div>
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-base font-extrabold text-myntra-ink">
                {user?.store_name || 'Admin Operations & AI Monitoring Dashboard'}
              </h2>
              {user?.store_id && (
                <span className="rounded-full bg-myntra-blush px-2.5 py-0.5 text-[11px] font-extrabold text-myntra-pink">
                  Store #{user.store_id}
                </span>
              )}
            </div>
            <p className="text-xs text-myntra-muted">
              Tenant-Isolated Store Dashboard • Orders, Inventory, Returns, Weekly Reports &amp; AI Monitoring
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={handleRunAbandonedCarts}
            disabled={runningAbandoned}
            className="inline-flex items-center gap-1.5 rounded-lg border border-myntra-border bg-white px-3 py-1.5 text-xs font-bold text-myntra-ink hover:border-myntra-pink disabled:opacity-50"
            title="Check abandoned carts for this store right now"
          >
            <Bell className="h-3.5 w-3.5 text-myntra-pink" />
            {runningAbandoned ? 'Checking...' : 'Check Abandoned Carts'}
          </button>
          <button
            type="button"
            onClick={loadDashboard}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-lg bg-myntra-pink px-3 py-1.5 text-xs font-bold text-white hover:bg-myntra-pinkDark disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            Refresh
          </button>
        </div>
      </div>

      {toast && (
        <div className="flex items-center gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs font-bold text-emerald-800">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          {toast}
        </div>
      )}

      {/* KPI Strip */}
      {analytics && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
          <KpiCard label="Total Revenue" value={formatINR(analytics.total_revenue)} accent="pink" />
          <KpiCard label="Total Orders" value={analytics.total_orders} />
          <KpiCard label="Open Returns" value={`${analytics.open_returns} / ${analytics.total_returns}`} />
          <KpiCard label="Support Queue" value={analytics.open_support_tickets} accent="amber" />
          <KpiCard label="AI Chat Turns" value={analytics.total_chat_turns} />
          <KpiCard
            label="AI Cost (USD)"
            value={`$${Number(analytics.total_ai_cost_usd || 0).toFixed(5)}`}
            accent="pink"
          />
        </div>
      )}

      {/* Section Tabs */}
      <div className="flex flex-wrap gap-2">
        {[
          { id: 'orders', label: `Orders (${orders.length})`, icon: Package },
          { id: 'returns', label: `Returns (${returns.length})`, icon: RotateCcw },
          { id: 'inventory', label: `Inventory (${products.length})`, icon: Boxes },
          { id: 'weekly_report', label: 'Weekly Report', icon: FileBarChart2 },
          { id: 'chats', label: `AI Chat Monitor (${chats.length})`, icon: MessageSquare },
          { id: 'tools', label: `Tool Logs (${toolLogs.length})`, icon: Wrench },
          { id: 'analytics', label: 'Daily Analytics & Cost', icon: BarChart3 },
          { id: 'support', label: `Human Support (${tickets.length})`, icon: Headphones },
          { id: 'emails', label: `Email Log (${emails.length})`, icon: Mail },
          { id: 'invites', label: `Admin Invites (${invitations.length})`, icon: KeyRound },
        ].map((tab) => {
          const Icon = tab.icon;
          const active = section === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              onClick={() => setSection(tab.id)}
              className={`inline-flex items-center gap-1.5 rounded-xl px-4 py-2 text-xs font-extrabold transition ${
                active
                  ? 'bg-myntra-ink text-white shadow-sm'
                  : 'border border-myntra-border bg-white text-myntra-ink hover:border-myntra-pink'
              }`}
            >
              <Icon className="h-3.5 w-3.5" />
              {tab.label}
            </button>
          );
        })}
      </div>

      {/* Main Section Panel */}
      <div className="overflow-hidden rounded-2xl border border-myntra-border bg-white shadow-sm">
        {/* 1. ORDERS MANAGER */}
        {section === 'orders' && (
          <div className="p-4">
            <div className="mb-3 flex items-center justify-between gap-2">
              <h3 className="text-sm font-extrabold text-myntra-ink">
                Order Fulfillment &amp; Automated Shipping Updates
              </h3>
              <select
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
                className="rounded-lg border border-myntra-border px-2.5 py-1.5 text-xs font-semibold"
              >
                <option value="">All Statuses</option>
                {ORDER_STATUSES.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-myntra-border bg-myntra-surface/60 text-[11px] uppercase text-myntra-muted">
                  <tr>
                    <th className="px-3 py-2.5">Order &amp; Date</th>
                    <th className="px-3 py-2.5">Customer</th>
                    <th className="px-3 py-2.5">Ordered Items</th>
                    <th className="px-3 py-2.5">Total</th>
                    <th className="px-3 py-2.5">Status (Auto-Emails on Ship/Deliver/Cancel)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-myntra-border">
                  {orders.map((o) => (
                    <tr key={o.order_id} className="align-top hover:bg-myntra-surface/40">
                      <td className="px-3 py-2.5">
                        <p className="font-extrabold text-myntra-ink">#{o.order_id}</p>
                        <p className="text-[10px] text-myntra-muted">
                          {new Date(o.created_at).toLocaleString('en-IN')}
                        </p>
                      </td>
                      <td className="px-3 py-2.5">
                        <p className="font-bold text-myntra-ink">{o.customer_name}</p>
                        <p className="text-[11px] text-myntra-muted">{o.customer_email}</p>
                      </td>
                      <td className="px-3 py-2.5">
                        {o.items && o.items.length > 0 ? (
                          <ul className="space-y-0.5 text-[11px]">
                            {o.items.map((it, idx) => (
                              <li key={`${o.order_id}-${it.product_id}-${idx}`}>
                                <span className="font-semibold text-myntra-ink">
                                  {it.brand} {it.product_name}
                                </span>{' '}
                                <span className="text-myntra-muted">
                                  (Size {it.size} × {it.quantity} • {formatINR(it.price)})
                                </span>
                              </li>
                            ))}
                          </ul>
                        ) : (
                          <span>{o.item_count} item(s)</span>
                        )}
                      </td>
                      <td className="px-3 py-2.5 font-extrabold">{formatINR(o.total)}</td>
                      <td className="px-3 py-2.5">
                        <select
                          value={o.status}
                          onChange={(e) => handleOrderStatusChange(o.order_id, e.target.value)}
                          className="rounded-lg border border-myntra-border bg-white px-2.5 py-1 text-xs font-bold focus:border-myntra-pink focus:outline-none"
                        >
                          {ORDER_STATUSES.map((st) => (
                            <option key={st} value={st}>
                              {st}
                            </option>
                          ))}
                        </select>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {/* 2. RETURNS TRACKER */}
        {section === 'returns' && (
          <div className="p-4">
            <h3 className="mb-3 text-sm font-extrabold text-myntra-ink">Return Request Tracking</h3>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-myntra-border bg-myntra-surface/60 text-[11px] uppercase text-myntra-muted">
                  <tr>
                    <th className="px-3 py-2.5">Return</th>
                    <th className="px-3 py-2.5">Order</th>
                    <th className="px-3 py-2.5">Return Date</th>
                    <th className="px-3 py-2.5">Customer</th>
                    <th className="px-3 py-2.5">Reason</th>
                    <th className="px-3 py-2.5">Refund Amt</th>
                    <th className="px-3 py-2.5">Status</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-myntra-border">
                  {returns.map((r) => (
                    <tr key={r.return_id} className="hover:bg-myntra-surface/40">
                      <td className="px-3 py-2.5 font-extrabold">#{r.return_id}</td>
                      <td className="px-3 py-2.5 font-bold">#{r.order_id}</td>
                      <td className="px-3 py-2.5 text-[11px] text-myntra-muted">
                        {new Date(r.created_at).toLocaleString('en-IN')}
                      </td>
                      <td className="px-3 py-2.5">{r.customer_name}</td>
                      <td className="max-w-xs px-3 py-2.5 text-myntra-muted">{r.reason}</td>
                      <td className="px-3 py-2.5 font-extrabold">{formatINR(r.order_total)}</td>
                      <td className="px-3 py-2.5">
                        <select
                          value={r.status}
                          onChange={(e) => handleReturnStatusChange(r.return_id, e.target.value)}
                          className="rounded-lg border border-myntra-border bg-white px-2.5 py-1 text-xs font-bold"
                        >
                          {RETURN_STATUSES.map((st) => (
                            <option key={st} value={st}>
                              {st}
                            </option>
                          ))}
                        </select>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {/* 3. AI CHAT MONITOR */}
        {section === 'chats' && (
          <div className="space-y-3 p-4">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-extrabold text-myntra-ink">Live AI Conversation Monitor</h3>
              {analytics?.top_tools_called?.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                  <BarChart3 className="h-3.5 w-3.5 text-myntra-pink" />
                  {analytics.top_tools_called.slice(0, 4).map((t) => (
                    <span
                      key={t.tool}
                      className="rounded-full bg-myntra-blush px-2 py-0.5 font-bold text-myntra-pink"
                    >
                      {t.tool}: {t.count}
                    </span>
                  ))}
                </div>
              )}
            </div>
            {chats.length === 0 ? (
              <p className="py-8 text-center text-xs text-myntra-muted">
                No AI chat turns logged yet. Send a message in Shopping Chat to see live monitoring!
              </p>
            ) : (
              chats.map((c) => (
                <div key={c.log_id} className="rounded-xl border border-myntra-border p-3.5 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-extrabold text-myntra-ink">
                      {c.customer_name} • Session {c.session_id.slice(0, 8)}
                    </span>
                    <div className="flex items-center gap-2">
                      {c.escalated_to_human && (
                        <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-bold text-amber-800">
                          ESCALATED TO HUMAN
                        </span>
                      )}
                      <span className="text-[11px] text-myntra-muted">
                        {new Date(c.created_at).toLocaleString('en-IN')}
                      </span>
                    </div>
                  </div>
                  <p className="mt-2 rounded-lg bg-myntra-surface px-3 py-2 font-semibold text-myntra-ink">
                    Customer: {c.user_message}
                  </p>
                  <p className="mt-1.5 whitespace-pre-wrap px-1 text-myntra-muted">
                    AI: {c.ai_reply}
                  </p>
                  {c.tools_called.length > 0 && (
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {c.tools_called.map((tool, i) => (
                        <span
                          key={`${tool}-${i}`}
                          className="inline-flex items-center gap-1 rounded bg-myntra-blush px-2 py-0.5 text-[10px] font-bold text-myntra-pink"
                        >
                          <Wrench className="h-2.5 w-2.5" />
                          {tool}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              ))
            )}
          </div>
        )}

        {/* 3B. DETAILED AI TOOL EXECUTION LOGS */}
        {section === 'tools' && (
          <div className="space-y-3 p-4">
            <div>
              <h3 className="text-sm font-extrabold text-myntra-ink">
                AI Tool Execution Audit Log (PII-Masked Input &amp; Output JSON)
              </h3>
              <p className="text-[11px] text-myntra-muted">
                Every backend tool executed by the AI agent is recorded with arguments, result payload, latency, and status.
              </p>
            </div>
            {toolLogs.length === 0 ? (
              <p className="py-8 text-center text-xs text-myntra-muted">
                No tool executions logged yet. Chat with the AI assistant to search products or check orders!
              </p>
            ) : (
              toolLogs.map((tl) => (
                <div key={tl.exec_id} className="rounded-xl border border-myntra-border p-3 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="inline-flex items-center gap-1 rounded-md bg-myntra-blush px-2 py-0.5 font-mono text-[11px] font-bold text-myntra-pink">
                        <Wrench className="h-3 w-3" />
                        {tl.tool_name}
                      </span>
                      <span className="font-bold text-myntra-ink">{tl.customer_name}</span>
                      <span className="text-[11px] text-myntra-muted">{tl.duration_ms} ms</span>
                    </div>
                    <div className="flex items-center gap-2">
                      <span
                        className={`rounded-full px-2 py-0.5 text-[10px] font-bold ${
                          tl.execution_status === 'SUCCESS'
                            ? 'bg-emerald-100 text-emerald-800'
                            : 'bg-red-100 text-red-800'
                        }`}
                      >
                        {tl.execution_status}
                      </span>
                      <span className="text-[11px] text-myntra-muted">
                        {new Date(tl.executed_at).toLocaleString('en-IN')}
                      </span>
                    </div>
                  </div>
                  <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
                    <div>
                      <p className="mb-1 text-[10px] font-extrabold uppercase text-myntra-muted">Input JSON</p>
                      <pre className="max-h-32 overflow-auto rounded-lg bg-myntra-surface/70 p-2 font-mono text-[10px] text-myntra-ink">
                        {tl.tool_input_json}
                      </pre>
                    </div>
                    <div>
                      <p className="mb-1 text-[10px] font-extrabold uppercase text-myntra-muted">Output JSON</p>
                      <pre className="max-h-32 overflow-auto rounded-lg bg-myntra-surface/70 p-2 font-mono text-[10px] text-myntra-ink">
                        {tl.tool_output_json}
                      </pre>
                    </div>
                  </div>
                </div>
              ))
            )}
          </div>
        )}

        {/* 3C. DAILY ANALYTICS & ACTUAL AI COST */}
        {section === 'analytics' && (
          <div className="space-y-4 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-extrabold text-myntra-ink">
                  Daily Operational Metrics &amp; Actual Gemini AI Cost (Last 14 Days)
                </h3>
                <p className="text-[11px] text-myntra-muted">
                  {dailyAnalytics?.pricing_note ||
                    'Calculated from real Gemini usage_metadata token counts recorded per chat turn.'}
                </p>
              </div>
              {dailyAnalytics && (
                <div className="flex flex-wrap gap-2 text-xs">
                  <span className="rounded-lg bg-myntra-surface px-3 py-1.5 font-bold text-myntra-ink">
                    14d Tokens: {Number(dailyAnalytics.total_ai_tokens || 0).toLocaleString('en-IN')}
                  </span>
                  <span className="rounded-lg bg-myntra-blush px-3 py-1.5 font-extrabold text-myntra-pink">
                    14d AI Cost: ${Number(dailyAnalytics.total_ai_cost_usd || 0).toFixed(6)} USD
                  </span>
                </div>
              )}
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-myntra-border bg-myntra-surface/60 text-[11px] uppercase text-myntra-muted">
                  <tr>
                    <th className="px-3 py-2.5">Date (UTC)</th>
                    <th className="px-3 py-2.5">Chats</th>
                    <th className="px-3 py-2.5">Orders (AI)</th>
                    <th className="px-3 py-2.5">Returns</th>
                    <th className="px-3 py-2.5">Handoffs</th>
                    <th className="px-3 py-2.5">Tool Calls</th>
                    <th className="px-3 py-2.5">Gemini Tokens</th>
                    <th className="px-3 py-2.5">Actual AI Cost (USD)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-myntra-border">
                  {(dailyAnalytics?.daily || []).map((row) => (
                    <tr key={row.date} className="hover:bg-myntra-surface/40">
                      <td className="px-3 py-2 font-mono font-bold text-myntra-ink">{row.date}</td>
                      <td className="px-3 py-2">{row.chats_count}</td>
                      <td className="px-3 py-2">
                        <span className="font-bold">{row.orders_count}</span>{' '}
                        <span className="text-[11px] text-myntra-muted">({row.ai_orders_count} via AI)</span>
                      </td>
                      <td className="px-3 py-2">{row.returns_count}</td>
                      <td className="px-3 py-2">{row.handoffs_count}</td>
                      <td className="px-3 py-2">{row.tool_calls_count}</td>
                      <td className="px-3 py-2 font-mono">
                        {Number(row.total_tokens || 0).toLocaleString('en-IN')}
                      </td>
                      <td className="px-3 py-2 font-mono font-bold text-myntra-pink">
                        ${Number(row.ai_cost_usd || 0).toFixed(6)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {/* 4. HUMAN SUPPORT HANDOFF QUEUE */}
        {section === 'support' && (
          <div className="space-y-3 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-extrabold text-myntra-ink">Human Support Handoff Queue</h3>
                <p className="text-[11px] text-myntra-muted">
                  Review each ticket&apos;s auto-generated chat summary, open the full conversation, and reply live into the customer&apos;s chat.
                </p>
              </div>
            </div>
            {tickets.length === 0 ? (
              <p className="py-8 text-center text-xs text-myntra-muted">
                No human support tickets yet. Customers can ask for a human in chat or click the Human Help button.
              </p>
            ) : (
              tickets.map((t) => {
                const draft = ticketEdits[t.ticket_id] || {};
                const isExpanded = expandedTicketId === t.ticket_id;
                const detail = ticketDetails[t.ticket_id];
                const replyText = replyDrafts[t.ticket_id] || '';
                const sendingReply = replySendingId === t.ticket_id;

                return (
                  <div key={t.ticket_id} className="rounded-xl border border-myntra-border p-4 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-extrabold text-myntra-ink">
                          Ticket #{t.ticket_id} — {t.customer_name} ({t.customer_email})
                        </span>
                        {t.order_id && (
                          <span className="rounded bg-myntra-surface px-1.5 py-0.5 font-bold">
                            Order #{t.order_id}
                          </span>
                        )}
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-bold text-slate-700">
                          {t.escalated_reason || 'CUSTOMER_REQUEST'} • {t.message_count || 0} msg(s)
                        </span>
                      </div>
                      <div className="flex items-center gap-2">
                        <span
                          className={`rounded-full px-2 py-0.5 text-[10px] font-bold ${
                            t.status === 'RESOLVED'
                              ? 'bg-emerald-100 text-emerald-800'
                              : t.priority === 'HIGH'
                              ? 'bg-red-100 text-red-800'
                              : 'bg-amber-100 text-amber-800'
                          }`}
                        >
                          {t.priority} PRIORITY • {t.status}
                        </span>
                        <button
                          type="button"
                          onClick={() => handleToggleTicketChat(t.ticket_id)}
                          className="inline-flex items-center gap-1 rounded-lg bg-myntra-ink px-2.5 py-1 text-[11px] font-extrabold text-white hover:bg-myntra-ink/90"
                        >
                          <MessageSquare className="h-3 w-3" />
                          {isExpanded ? 'Hide Chat' : 'Open Chat & Reply'}
                        </button>
                      </div>
                    </div>

                    {/* Short Auto-Generated Chat Summary */}
                    <div className="mt-2.5 rounded-lg border border-amber-200 bg-amber-50/70 p-2.5 text-myntra-ink">
                      <p className="text-[10px] font-extrabold uppercase tracking-wider text-amber-800">
                        Short Chat Summary
                      </p>
                      <p className="mt-0.5 text-xs leading-relaxed">
                        {t.conversation_summary || t.issue_summary}
                      </p>
                    </div>

                    {/* Expanded Conversation History + Live Dashboard Reply Composer */}
                    {isExpanded && (
                      <div className="mt-3 rounded-xl border border-myntra-border bg-myntra-surface/50 p-3">
                        <div className="mb-2 flex items-center justify-between">
                          <span className="text-[11px] font-extrabold uppercase tracking-wider text-myntra-ink">
                            Conversation History (Live Customer Chat)
                          </span>
                          <button
                            type="button"
                            onClick={async () => {
                              const refreshed = await api.admin.getSupportTicketDetail(t.ticket_id);
                              setTicketDetails((prev) => ({ ...prev, [t.ticket_id]: refreshed }));
                            }}
                            className="inline-flex items-center gap-1 text-[11px] font-bold text-myntra-pink hover:underline"
                          >
                            <RefreshCw className="h-3 w-3" />
                            Refresh Thread
                          </button>
                        </div>

                        <div className="max-h-64 space-y-2 overflow-y-auto rounded-lg border border-myntra-border bg-white p-3">
                          {!detail ? (
                            <p className="py-4 text-center text-[11px] text-myntra-muted">
                              Loading conversation history...
                            </p>
                          ) : detail.messages.length === 0 ? (
                            <p className="py-4 text-center text-[11px] text-myntra-muted">
                              No prior chat messages yet. Send a reply below to message the customer directly!
                            </p>
                          ) : (
                            detail.messages.map((m) => {
                              const isHuman = m.sender_role === 'HUMAN_AGENT';
                              const isCust = m.sender_role === 'CUSTOMER';
                              return (
                                <div
                                  key={m.message_id}
                                  className={`rounded-lg p-2.5 text-xs ${
                                    isHuman
                                      ? 'ml-6 border border-emerald-200 bg-emerald-50 text-emerald-950'
                                      : isCust
                                      ? 'mr-6 border border-pink-200 bg-myntra-blush/50 text-myntra-ink'
                                      : 'mr-6 border border-myntra-border bg-myntra-surface/70 text-myntra-ink'
                                  }`}
                                >
                                  <div className="mb-1 flex items-center justify-between text-[10px] font-extrabold">
                                    <span>
                                      {isHuman
                                        ? `🎧 ${m.sender_name || 'Human Support Agent'}`
                                        : isCust
                                        ? `👤 ${t.customer_name}`
                                        : '🤖 Myntra AI'}
                                    </span>
                                    <span className="font-normal text-myntra-muted">
                                      {new Date(m.created_at).toLocaleTimeString('en-IN')}
                                    </span>
                                  </div>
                                  <p className="whitespace-pre-wrap leading-relaxed">{m.message_text}</p>
                                </div>
                              );
                            })
                          )}
                        </div>

                        <div className="mt-3 flex flex-col gap-2 sm:flex-row">
                          <input
                            type="text"
                            value={replyText}
                            onChange={(e) =>
                              setReplyDrafts((prev) => ({ ...prev, [t.ticket_id]: e.target.value }))
                            }
                            onKeyDown={(e) => {
                              if (e.key === 'Enter' && !e.shiftKey) {
                                e.preventDefault();
                                handleSendTicketReply(t.ticket_id, false);
                              }
                            }}
                            placeholder="Write a reply to appear directly in the customer's chat..."
                            className="flex-1 rounded-lg border border-myntra-border bg-white px-3 py-2 text-xs focus:border-myntra-pink focus:outline-none"
                          />
                          <button
                            type="button"
                            disabled={sendingReply || !replyText.trim()}
                            onClick={() => handleSendTicketReply(t.ticket_id, false)}
                            className="rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-extrabold text-white hover:bg-emerald-700 disabled:opacity-50"
                          >
                            {sendingReply ? 'Sending...' : 'Send Reply'}
                          </button>
                          <button
                            type="button"
                            disabled={sendingReply || !replyText.trim()}
                            onClick={() => handleSendTicketReply(t.ticket_id, true)}
                            className="rounded-lg bg-myntra-ink px-3.5 py-2 text-xs font-extrabold text-white hover:bg-myntra-ink/90 disabled:opacity-50"
                          >
                            Send &amp; Resolve
                          </button>
                        </div>
                      </div>
                    )}

                    <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-4">
                      <select
                        value={draft.status ?? t.status}
                        onChange={(e) =>
                          setTicketEdits((prev) => ({
                            ...prev,
                            [t.ticket_id]: { ...draft, status: e.target.value },
                          }))
                        }
                        className="rounded-lg border border-myntra-border px-2.5 py-1.5 text-xs font-bold"
                      >
                        {TICKET_STATUSES.map((st) => (
                          <option key={st} value={st}>
                            {st}
                          </option>
                        ))}
                      </select>

                      <input
                        type="text"
                        placeholder="Assign human agent..."
                        value={draft.assigned_agent ?? t.assigned_agent ?? ''}
                        onChange={(e) =>
                          setTicketEdits((prev) => ({
                            ...prev,
                            [t.ticket_id]: { ...draft, assigned_agent: e.target.value },
                          }))
                        }
                        className="rounded-lg border border-myntra-border px-2.5 py-1.5 text-xs"
                      />

                      <input
                        type="text"
                        placeholder="Resolution notes..."
                        value={draft.resolution_notes ?? t.resolution_notes ?? ''}
                        onChange={(e) =>
                          setTicketEdits((prev) => ({
                            ...prev,
                            [t.ticket_id]: { ...draft, resolution_notes: e.target.value },
                          }))
                        }
                        className="rounded-lg border border-myntra-border px-2.5 py-1.5 text-xs"
                      />

                      <button
                        type="button"
                        onClick={() => handleSaveTicket(t)}
                        className="rounded-lg bg-myntra-pink px-3 py-1.5 text-xs font-extrabold text-white hover:bg-myntra-pinkDark"
                      >
                        Save Handoff Update
                      </button>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        )}

        {/* 5. AUTOMATED EMAIL AUDIT LOG */}
        {section === 'emails' && (
          <div className="space-y-3 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-extrabold text-myntra-ink">
                  Automated Email Notification Audit Log
                </h3>
                <p className="text-[11px] text-myntra-muted">
                  Every email uses the customer&apos;s own registered PostgreSQL email address. Live vs simulated delivery is explicitly labeled.
                </p>
              </div>
              <button
                type="button"
                disabled={syncingInbox}
                onClick={handleSyncGmailReplies}
                className="inline-flex items-center gap-1.5 rounded-lg bg-myntra-ink px-3 py-1.5 text-xs font-extrabold text-white hover:bg-myntra-ink/90 disabled:opacity-50"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${syncingInbox ? 'animate-spin' : ''}`} />
                {syncingInbox ? 'Syncing Inbox...' : 'Sync Gmail RETURN Replies'}
              </button>
            </div>

            {returnConvs.length > 0 && (
              <div className="rounded-xl border border-myntra-border bg-myntra-surface/60 p-3">
                <p className="mb-2 text-[11px] font-extrabold uppercase tracking-wider text-myntra-ink">
                  Two-Step Email Return Conversations ({returnConvs.length})
                </p>
                <div className="flex flex-wrap gap-2">
                  {returnConvs.slice(0, 8).map((c) => (
                    <span
                      key={c.conversation_id}
                      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-bold ${
                        c.state === 'COMPLETED'
                          ? 'bg-emerald-100 text-emerald-800'
                          : c.state === 'AWAITING_REASON'
                          ? 'bg-amber-100 text-amber-800'
                          : 'bg-red-100 text-red-800'
                      }`}
                    >
                      Order #{c.order_id} • {c.state}
                      {c.return_id ? ` (Return #${c.return_id})` : ''}
                    </span>
                  ))}
                </div>
              </div>
            )}
            {emails.length === 0 ? (
              <p className="py-8 text-center text-xs text-myntra-muted">
                No automated emails logged yet. Place an order or update an order to SHIPPED!
              </p>
            ) : (
              emails.map((e) => {
                const isLiveSent = e.delivery_status === 'SENT' && !e.is_simulated;
                const isFailed = e.delivery_status === 'FAILED';
                const statusBadgeClass = isLiveSent
                  ? 'bg-emerald-100 text-emerald-800'
                  : isFailed
                  ? 'bg-red-100 text-red-800'
                  : 'bg-amber-100 text-amber-800';
                const statusLabel = isLiveSent
                  ? `LIVE SENT (${(e.provider || 'live').toUpperCase()})`
                  : isFailed
                  ? `FAILED (${(e.provider || 'error').toUpperCase()})`
                  : `SIMULATED (${(e.provider || 'log').toUpperCase()})`;

                return (
                  <div key={e.notification_id} className="rounded-xl border border-myntra-border p-3.5 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-extrabold text-myntra-ink">{e.subject}</span>
                        {e.order_id && (
                          <span className="rounded bg-myntra-surface px-1.5 py-0.5 text-[10px] font-bold text-myntra-ink">
                            Order #{e.order_id}
                          </span>
                        )}
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="rounded-full bg-myntra-blush px-2 py-0.5 text-[10px] font-bold text-myntra-pink">
                          {e.event_type}
                        </span>
                        <span className={`rounded-full px-2 py-0.5 text-[10px] font-bold ${statusBadgeClass}`}>
                          {statusLabel}
                        </span>
                        {!isLiveSent && (
                          <button
                            type="button"
                            onClick={() => handleRetryEmail(e.notification_id)}
                            className="inline-flex items-center gap-1 rounded-lg border border-myntra-border bg-white px-2 py-0.5 text-[10px] font-extrabold text-myntra-ink hover:border-myntra-pink hover:text-myntra-pink"
                          >
                            <RefreshCw className="h-2.5 w-2.5" />
                            Retry{e.retry_count > 0 ? ` (${e.retry_count})` : ''}
                          </button>
                        )}
                      </div>
                    </div>

                    <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-myntra-muted">
                      <span>
                        <strong>To:</strong> {e.recipient_email}
                      </span>
                      <span>
                        <strong>Created:</strong> {new Date(e.created_at).toLocaleString('en-IN')}
                      </span>
                      {e.sent_at && (
                        <span>
                          <strong>Sent:</strong> {new Date(e.sent_at).toLocaleString('en-IN')}
                        </span>
                      )}
                      {e.provider_message_id && (
                        <span className="font-mono text-[10px]">
                          ID: {e.provider_message_id}
                        </span>
                      )}
                    </div>

                    {e.error_message && (
                      <div className="mt-2 rounded-lg border border-red-200 bg-red-50 px-2.5 py-1.5 text-[11px] font-semibold text-red-700">
                        Provider Error: {e.error_message}
                      </div>
                    )}

                    <pre className="mt-2 whitespace-pre-wrap rounded-lg bg-myntra-surface/60 p-2.5 font-sans text-[11px] text-myntra-ink">
                      {e.body}
                    </pre>
                  </div>
                );
              })
            )}
          </div>
        )}

        {/* 6. ADMIN INVITATION CODES */}
        {section === 'invites' && (
          <div className="space-y-4 p-4">
            <div className="flex flex-col justify-between gap-2 sm:flex-row sm:items-center">
              <div>
                <h3 className="text-sm font-extrabold text-myntra-ink">
                  Admin Invitation Codes (Hashed &amp; Revocable)
                </h3>
                <p className="text-xs text-myntra-muted">
                  Generate single- or limited-use codes required on the Admin Register page.
                </p>
              </div>
            </div>

            <form
              onSubmit={handleCreateInvitation}
              className="grid grid-cols-1 gap-2 rounded-xl border border-myntra-border bg-myntra-surface/60 p-3 sm:grid-cols-4"
            >
              <input
                type="text"
                value={newInviteLabel}
                onChange={(e) => setNewInviteLabel(e.target.value)}
                placeholder="Label (e.g. Support Manager)"
                className="rounded-lg border border-myntra-border bg-white px-3 py-1.5 text-xs sm:col-span-2"
              />
              <input
                type="number"
                min={1}
                max={20}
                value={newInviteUses}
                onChange={(e) => setNewInviteUses(e.target.value)}
                className="rounded-lg border border-myntra-border bg-white px-3 py-1.5 text-xs"
                title="Maximum uses"
              />
              <button
                type="submit"
                className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-myntra-pink px-3 py-1.5 text-xs font-extrabold text-white hover:bg-myntra-pinkDark"
              >
                <Plus className="h-3.5 w-3.5" />
                Generate Code
              </button>
            </form>

            {freshInviteCode && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-300 bg-emerald-50 p-3 text-xs">
                <div>
                  <p className="font-extrabold text-emerald-900">
                    New Invitation Code (copy now — shown once!):
                  </p>
                  <code className="mt-1 block font-mono text-sm font-bold text-emerald-800">
                    {freshInviteCode}
                  </code>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    navigator.clipboard?.writeText(freshInviteCode);
                    showToast('Invitation code copied to clipboard!');
                  }}
                  className="inline-flex items-center gap-1 rounded-lg bg-emerald-700 px-3 py-1.5 text-xs font-bold text-white hover:bg-emerald-800"
                >
                  <Copy className="h-3.5 w-3.5" />
                  Copy Code
                </button>
              </div>
            )}

            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-myntra-border bg-myntra-surface/60 text-[11px] uppercase text-myntra-muted">
                  <tr>
                    <th className="px-3 py-2">Prefix</th>
                    <th className="px-3 py-2">Label</th>
                    <th className="px-3 py-2">Usage</th>
                    <th className="px-3 py-2">Status</th>
                    <th className="px-3 py-2">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-myntra-border">
                  {invitations.map((inv) => (
                    <tr key={inv.invite_id}>
                      <td className="px-3 py-2 font-mono font-bold">{inv.code_prefix}***</td>
                      <td className="px-3 py-2 font-semibold">{inv.label}</td>
                      <td className="px-3 py-2">
                        {inv.uses_count} / {inv.max_uses}
                      </td>
                      <td className="px-3 py-2">
                        <span
                          className={`rounded-full px-2 py-0.5 text-[10px] font-bold ${
                            inv.is_active
                              ? 'bg-emerald-100 text-emerald-800'
                              : 'bg-gray-200 text-gray-600'
                          }`}
                        >
                          {inv.revoked_at ? 'REVOKED' : inv.is_active ? 'ACTIVE' : 'USED / EXPIRED'}
                        </span>
                      </td>
                      <td className="px-3 py-2">
                        {inv.is_active && (
                          <button
                            type="button"
                            onClick={() => handleRevokeInvitation(inv.invite_id)}
                            className="inline-flex items-center gap-1 rounded-lg border border-red-200 bg-red-50 px-2.5 py-1 text-[11px] font-bold text-red-700 hover:bg-red-100"
                          >
                            <Ban className="h-3 w-3" />
                            Revoke
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {/* 9. INVENTORY & BACK-IN-STOCK ALERTS (BONUS TASK 4) */}
        {section === 'inventory' && (
          <div className="space-y-5 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-extrabold text-myntra-ink">
                  Store Inventory &amp; Back-in-Stock Notifications
                </h3>
                <p className="text-xs text-myntra-muted">
                  Updating any out-of-stock variant from 0 → &gt;0 automatically emails subscribed customers.
                </p>
              </div>
              <span className="rounded-full bg-myntra-blush px-3 py-1 text-xs font-bold text-myntra-pink">
                {stockAlerts.filter((a) => a.status === 'ACTIVE').length} Active Back-in-Stock Alert(s)
              </span>
            </div>

            {/* Add Product Form */}
            <form
              onSubmit={handleCreateProduct}
              className="grid grid-cols-2 gap-2 rounded-xl border border-myntra-border bg-myntra-surface/40 p-3 sm:grid-cols-8"
            >
              <input
                type="text"
                required
                placeholder="Brand"
                value={newProductForm.brand}
                onChange={(e) => setNewProductForm((p) => ({ ...p, brand: e.target.value }))}
                className="rounded-lg border border-myntra-border bg-white px-2.5 py-1.5 text-xs"
              />
              <input
                type="text"
                required
                placeholder="Product Name"
                value={newProductForm.name}
                onChange={(e) => setNewProductForm((p) => ({ ...p, name: e.target.value }))}
                className="col-span-2 rounded-lg border border-myntra-border bg-white px-2.5 py-1.5 text-xs"
              />
              <select
                value={newProductForm.category}
                onChange={(e) => setNewProductForm((p) => ({ ...p, category: e.target.value }))}
                className="rounded-lg border border-myntra-border bg-white px-2.5 py-1.5 text-xs font-semibold"
              >
                {['Shirts', 'T-Shirts', 'Jeans', 'Shoes', 'Dresses', 'Accessories'].map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
              <input
                type="text"
                required
                placeholder="Colour"
                value={newProductForm.colour}
                onChange={(e) => setNewProductForm((p) => ({ ...p, colour: e.target.value }))}
                className="rounded-lg border border-myntra-border bg-white px-2.5 py-1.5 text-xs"
              />
              <input
                type="number"
                required
                min="1"
                placeholder="Price ₹"
                value={newProductForm.price}
                onChange={(e) => setNewProductForm((p) => ({ ...p, price: e.target.value }))}
                className="rounded-lg border border-myntra-border bg-white px-2.5 py-1.5 text-xs"
              />
              <div className="flex gap-1">
                <input
                  type="text"
                  required
                  placeholder="Size"
                  value={newProductForm.size}
                  onChange={(e) => setNewProductForm((p) => ({ ...p, size: e.target.value }))}
                  className="w-1/2 rounded-lg border border-myntra-border bg-white px-2 py-1.5 text-xs"
                />
                <input
                  type="number"
                  required
                  min="0"
                  placeholder="Qty"
                  value={newProductForm.stock}
                  onChange={(e) => setNewProductForm((p) => ({ ...p, stock: e.target.value }))}
                  className="w-1/2 rounded-lg border border-myntra-border bg-white px-2 py-1.5 text-xs"
                />
              </div>
              <button
                type="submit"
                disabled={creatingProduct}
                className="inline-flex items-center justify-center gap-1 rounded-lg bg-myntra-ink px-3 py-1.5 text-xs font-bold text-white hover:bg-slate-800 disabled:opacity-50"
              >
                <Plus className="h-3.5 w-3.5" />
                Add
              </button>
            </form>

            {products.length === 0 ? (
              <div className="rounded-xl border border-dashed border-myntra-border p-6 text-center text-xs text-myntra-muted">
                No products in this store yet. Add your first product above!
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-myntra-border bg-myntra-surface/60 text-[11px] uppercase text-myntra-muted">
                    <tr>
                      <th className="px-3 py-2">Product</th>
                      <th className="px-3 py-2">Category / Colour</th>
                      <th className="px-3 py-2">Price</th>
                      <th className="px-3 py-2">Sizes &amp; Live Stock Control</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-myntra-border">
                    {products.map((p) => (
                      <tr key={p.product_id} className="align-top">
                        <td className="px-3 py-2.5">
                          <p className="font-bold text-myntra-ink">
                            #{p.product_id} • {p.brand} {p.name}
                          </p>
                        </td>
                        <td className="px-3 py-2.5 text-myntra-muted">
                          {p.category} • {p.colour}
                        </td>
                        <td className="px-3 py-2.5 font-bold">{formatINR(p.price)}</td>
                        <td className="px-3 py-2.5">
                          <div className="flex flex-wrap gap-2">
                            {p.variants.map((v) => (
                              <div
                                key={v.variant_id}
                                className={`flex items-center gap-1.5 rounded-lg border px-2 py-1 ${
                                  v.stock === 0
                                    ? 'border-red-200 bg-red-50/60'
                                    : 'border-myntra-border bg-myntra-surface/40'
                                }`}
                              >
                                <span className="font-bold text-myntra-ink">{v.size}</span>
                                <input
                                  type="number"
                                  min="0"
                                  value={stockDrafts[v.variant_id] ?? String(v.stock)}
                                  onChange={(e) =>
                                    setStockDrafts((prev) => ({
                                      ...prev,
                                      [v.variant_id]: e.target.value,
                                    }))
                                  }
                                  className="w-14 rounded border border-myntra-border bg-white px-1.5 py-0.5 text-center text-xs font-bold"
                                />
                                <button
                                  type="button"
                                  disabled={savingVariantId === v.variant_id}
                                  onClick={() =>
                                    handleUpdateVariantStock(p.product_id, v.variant_id, v.stock)
                                  }
                                  className="rounded bg-myntra-pink px-2 py-0.5 text-[10px] font-bold text-white hover:bg-myntra-pinkDark disabled:opacity-50"
                                >
                                  Save
                                </button>
                                {v.active_stock_alerts > 0 && (
                                  <span className="rounded-full bg-amber-100 px-1.5 py-0.5 text-[10px] font-extrabold text-amber-800">
                                    {v.active_stock_alerts} waiting
                                  </span>
                                )}
                              </div>
                            ))}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}

        {/* 10. WEEKLY STORE REPORT (BONUS TASK 6) */}
        {section === 'weekly_report' && (
          <div className="space-y-5 p-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h3 className="text-sm font-extrabold text-myntra-ink">
                  Weekly Store Performance &amp; AI Cost Report
                </h3>
                <p className="text-xs text-myntra-muted">
                  Real 7-day PostgreSQL metrics strictly for {user?.store_name || `Store #${user?.store_id}`} •
                  Emails go to <strong>{user?.email}</strong>
                </p>
              </div>
              <button
                type="button"
                onClick={handleSendWeeklyReportNow}
                disabled={sendingWeekly}
                className="inline-flex items-center gap-1.5 rounded-xl bg-myntra-pink px-4 py-2 text-xs font-extrabold text-white shadow-sm hover:bg-myntra-pinkDark disabled:opacity-50"
              >
                <Send className="h-3.5 w-3.5" />
                {sendingWeekly ? 'Sending report...' : 'Send now'}
              </button>
            </div>

            {weeklyFeedback && (
              <div
                className={`rounded-xl border px-4 py-2.5 text-xs font-bold ${
                  weeklyFeedback.ok
                    ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                    : 'border-red-200 bg-red-50 text-red-700'
                }`}
              >
                {weeklyFeedback.message}
              </div>
            )}

            {weeklyPreview && (
              <div className="space-y-3">
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
                  <KpiCard label="Customer Chats (7d)" value={weeklyPreview.total_chats} />
                  <KpiCard label="AI Orders (7d)" value={weeklyPreview.ai_orders} accent="pink" />
                  <KpiCard label="Total Returns (7d)" value={weeklyPreview.total_returns} />
                  <KpiCard label="Human Handoffs (7d)" value={weeklyPreview.human_handoffs} accent="amber" />
                  <KpiCard label="AI Tokens (7d)" value={weeklyPreview.total_ai_tokens.toLocaleString()} />
                  <KpiCard
                    label="Est. AI Cost (7d)"
                    value={`$${Number(weeklyPreview.estimated_ai_cost_usd || 0).toFixed(6)}`}
                    accent="pink"
                  />
                </div>
                <div className="rounded-xl border border-myntra-border bg-myntra-surface/40 p-3 text-xs">
                  <p className="font-bold text-myntra-ink">Top 3 Return Reasons (Last 7 Days)</p>
                  {weeklyPreview.top_return_reasons && weeklyPreview.top_return_reasons.length > 0 ? (
                    <ol className="mt-1.5 list-decimal space-y-1 pl-5 text-myntra-ink">
                      {weeklyPreview.top_return_reasons.map((r, idx) => (
                        <li key={idx}>
                          <span className="font-semibold">{r.reason}</span> — {r.count} return(s)
                        </li>
                      ))}
                    </ol>
                  ) : (
                    <p className="mt-1 text-myntra-muted">No returns recorded for this store in the last 7 days.</p>
                  )}
                  <p className="mt-2 text-[11px] text-myntra-muted">{weeklyPreview.cost_note}</p>
                </div>
              </div>
            )}

            <div>
              <h4 className="mb-2 text-xs font-extrabold uppercase tracking-wider text-myntra-muted">
                Sent Report History ({weeklyHistory.length})
              </h4>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-myntra-border bg-myntra-surface/60 text-[11px] uppercase text-myntra-muted">
                    <tr>
                      <th className="px-3 py-2">Report</th>
                      <th className="px-3 py-2">Trigger</th>
                      <th className="px-3 py-2">Recipient</th>
                      <th className="px-3 py-2">Metrics</th>
                      <th className="px-3 py-2">Status</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-myntra-border">
                    {weeklyHistory.length === 0 ? (
                      <tr>
                        <td colSpan={5} className="px-3 py-4 text-center text-myntra-muted">
                          No weekly reports sent yet. Click <strong>Send now</strong> to generate and deliver one.
                        </td>
                      </tr>
                    ) : (
                      weeklyHistory.map((rep) => (
                        <tr key={rep.report_id}>
                          <td className="px-3 py-2 font-bold">
                            #{rep.report_id} • {rep.period_key}
                          </td>
                          <td className="px-3 py-2">{rep.trigger_type}</td>
                          <td className="px-3 py-2">{rep.recipient_email}</td>
                          <td className="px-3 py-2 text-[11px] text-myntra-muted">
                            {rep.total_chats} chats • {rep.ai_orders} AI orders • {rep.total_returns} returns •{' '}
                            {rep.human_handoffs} handoffs • ${Number(rep.estimated_ai_cost_usd || 0).toFixed(5)}
                          </td>
                          <td className="px-3 py-2">
                            <span
                              className={`rounded-full px-2 py-0.5 text-[10px] font-bold ${
                                rep.delivery_status === 'SENT' || rep.delivery_status === 'LOGGED'
                                  ? 'bg-emerald-100 text-emerald-800'
                                  : 'bg-red-100 text-red-700'
                              }`}
                            >
                              {rep.delivery_status}
                            </span>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

function KpiCard({ label, value, accent }) {
  return (
    <div className="rounded-2xl border border-myntra-border bg-white p-3.5 shadow-sm">
      <p className="text-[11px] font-bold uppercase tracking-wider text-myntra-muted">{label}</p>
      <p
        className={`mt-1 text-lg font-extrabold ${
          accent === 'pink'
            ? 'text-myntra-pink'
            : accent === 'amber'
            ? 'text-amber-600'
            : 'text-myntra-ink'
        }`}
      >
        {value}
      </p>
    </div>
  );
}
