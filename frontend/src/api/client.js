/**
 * Authenticated API client connecting React to the FastAPI backend.
 *
 * Phase 2 Security Upgrade:
 * - Attaches `Authorization: Bearer <jwt>` automatically on every request.
 * - Never sends hardcoded `X-Customer-Id` or `X-Admin-Key` secrets from frontend code.
 */

const API_BASE = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/+$/, '');
const TOKEN_STORAGE_KEY = 'myntra_ai_auth_token';

export function getAuthToken() {
  try {
    return window.localStorage.getItem(TOKEN_STORAGE_KEY) || '';
  } catch {
    return '';
  }
}

export function setAuthToken(token) {
  try {
    if (token) {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, token);
    } else {
      window.localStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch {
    // Ignore storage errors in private browsing contexts
  }
}

export function clearAuthToken() {
  setAuthToken('');
}

async function request(path, options = {}) {
  const token = getAuthToken();
  const headers = {
    'Content-Type': 'application/json',
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(options.headers || {}),
  };

  const response = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
  });

  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    let message = data.detail || data.error || `Request failed (${response.status})`;
    if (Array.isArray(data.detail) && data.detail.length > 0) {
      message = data.detail.map((d) => d.msg || String(d)).join(' ');
    }
    const err = new Error(message);
    err.status = response.status;
    err.errorCode = data.error_code;
    throw err;
  }
  return data;
}

export function formatINR(amount) {
  const num = Number(amount || 0);
  return `₹${num.toLocaleString('en-IN', {
    minimumFractionDigits: num % 1 === 0 ? 0 : 2,
    maximumFractionDigits: 2,
  })}`;
}

export const api = {
  // Phase 2 & 8: Multi-Store Authentication & Secure Logout
  auth: {
    listStores: () => request('/api/stores'),
    registerCustomer: (payload) =>
      request('/api/auth/customer/register', {
        method: 'POST',
        body: JSON.stringify(payload),
      }),
    loginCustomer: (email, password) =>
      request('/api/auth/customer/login', {
        method: 'POST',
        body: JSON.stringify({ email, password }),
      }),
    registerStore: (payload) =>
      request('/api/auth/store/register', {
        method: 'POST',
        body: JSON.stringify(payload),
      }),
    registerAdmin: (payload) =>
      request('/api/auth/admin/register', {
        method: 'POST',
        body: JSON.stringify(payload),
      }),
    loginAdmin: (email, password) =>
      request('/api/auth/admin/login', {
        method: 'POST',
        body: JSON.stringify({ email, password }),
      }),
    logout: () => request('/api/auth/logout', { method: 'POST' }),
    me: () => request('/api/auth/me'),
  },

  getMe: () => request('/api/me'),
  getCart: () => request('/api/cart'),
  addToCart: (productId, size, quantity = 1) =>
    request('/api/cart/items', {
      method: 'POST',
      body: JSON.stringify({ product_id: productId, size, quantity }),
    }),
  removeCartItem: (cartItemId) =>
    request(`/api/cart/items/${cartItemId}`, { method: 'DELETE' }),
  updateCartItem: (cartItemId, quantity) =>
    request(`/api/cart/items/${cartItemId}`, {
      method: 'PATCH',
      body: JSON.stringify({ quantity }),
    }),
  clearCart: () => request('/api/cart', { method: 'DELETE' }),
  validateCartStock: () => request('/api/cart/validate-stock'),
  getProduct: (productId) => request(`/api/products/${productId}`),
  sendChat: (message, sessionId) =>
    request('/api/chat', {
      method: 'POST',
      body: JSON.stringify({ message, session_id: sessionId || null }),
    }),
  getLatestChatSession: () => request('/api/chat/sessions/latest'),
  getChatSessionMessages: (sessionId) =>
    request(`/api/chat/sessions/${encodeURIComponent(sessionId)}/messages`),
  clearChat: (sessionId) =>
    request(`/api/chat/${encodeURIComponent(sessionId)}`, { method: 'DELETE' }),
  initiateCheckout: () =>
    request('/api/orders/checkout/initiate', { method: 'POST' }),
  cancelCheckout: () =>
    request('/api/orders/checkout/cancel', { method: 'POST' }),
  getPendingCheckout: () => request('/api/orders/checkout/pending'),
  confirmCheckout: (confirmationToken) =>
    request('/api/orders/checkout/confirm', {
      method: 'POST',
      body: JSON.stringify({ confirmation_token: confirmationToken }),
    }),
  placeOrder: () => request('/api/orders/place', { method: 'POST' }),
  getMyOrders: () => request('/api/orders'),
  trackOrder: (orderId) => request(`/api/orders/${orderId}/track`),
  cancelOrder: (orderId) =>
    request(`/api/orders/${orderId}/cancel`, { method: 'POST' }),
  checkReturnEligibility: (orderId) =>
    request(`/api/orders/${orderId}/return-eligibility`),
  startReturn: (orderId, reason) =>
    request(`/api/orders/${orderId}/return`, {
      method: 'POST',
      body: JSON.stringify({ reason }),
    }),
  getNotifications: () => request('/api/notifications'),
  requestHumanSupport: (issueSummary, orderId = null, sessionId = null, priority = 'MEDIUM') =>
    request('/api/support/handoff', {
      method: 'POST',
      body: JSON.stringify({
        issue_summary: issueSummary,
        order_id: orderId,
        session_id: sessionId,
        priority,
      }),
    }),

  // Admin Dashboard APIs (authenticated strictly via ADMIN Bearer JWT)
  admin: {
    getAnalytics: () => request('/api/admin/analytics'),
    getDailyAnalytics: (days = 14) => request(`/api/admin/analytics/daily?days=${days}`),
    getToolLogs: (toolName = '') =>
      request(`/api/admin/tool-logs${toolName ? `?tool_name=${encodeURIComponent(toolName)}` : ''}`),
    getOrders: (status = '') =>
      request(`/api/admin/orders${status ? `?status=${encodeURIComponent(status)}` : ''}`),
    updateOrderStatus: (orderId, status) =>
      request(`/api/admin/orders/${orderId}/status`, {
        method: 'PATCH',
        body: JSON.stringify({ status }),
      }),
    getReturns: () => request('/api/admin/returns'),
    updateReturnStatus: (returnId, status) =>
      request(`/api/admin/returns/${returnId}/status`, {
        method: 'PATCH',
        body: JSON.stringify({ status }),
      }),
    getChats: () => request('/api/admin/chats'),
    getSupportTickets: () => request('/api/admin/support-tickets'),
    getSupportTicketDetail: (ticketId) => request(`/api/admin/support-tickets/${ticketId}`),
    replySupportTicket: (ticketId, message, resolveTicket = false) =>
      request(`/api/admin/support-tickets/${ticketId}/reply`, {
        method: 'POST',
        body: JSON.stringify({ message, resolve_ticket: resolveTicket }),
      }),
    updateSupportTicket: (ticketId, payload) =>
      request(`/api/admin/support-tickets/${ticketId}`, {
        method: 'PATCH',
        body: JSON.stringify(payload),
      }),
    getNotifications: () => request('/api/admin/notifications'),
    retryNotification: (notificationId) =>
      request(`/api/admin/notifications/${notificationId}/retry`, { method: 'POST' }),
    syncGmailReplies: () => request('/api/admin/emails/sync-inbox', { method: 'POST' }),
    getReturnConversations: () => request('/api/admin/emails/return-conversations'),
    getInvitations: () => request('/api/admin/invitations'),
    createInvitation: (payload) =>
      request('/api/admin/invitations', {
        method: 'POST',
        body: JSON.stringify(payload),
      }),
    revokeInvitation: (inviteId) =>
      request(`/api/admin/invitations/${inviteId}/revoke`, { method: 'POST' }),
    // Bonus Task 4: Store Inventory & Back-in-Stock Alerts
    getProducts: () => request('/api/admin/products'),
    createProduct: (payload) =>
      request('/api/admin/products', {
        method: 'POST',
        body: JSON.stringify(payload),
      }),
    updateVariantStock: (productId, variantId, stock) =>
      request(`/api/admin/products/${productId}/variants/${variantId}/stock`, {
        method: 'PATCH',
        body: JSON.stringify({ stock }),
      }),
    getStockAlerts: () => request('/api/admin/stock-alerts'),
    // Bonus Task 5: Abandoned Cart Reminders
    runAbandonedCarts: (delayMinutes = null) =>
      request(
        `/api/admin/abandoned-carts/run${
          delayMinutes !== null ? `?delay_minutes=${encodeURIComponent(delayMinutes)}` : ''
        }`,
        { method: 'POST' }
      ),
    // Bonus Task 6: Weekly Store Report
    getWeeklyReportPreview: (days = 7) =>
      request(`/api/admin/weekly-report/preview?days=${days}`),
    sendWeeklyReportNow: (days = 7) =>
      request(`/api/admin/weekly-report/send-now?days=${days}`, { method: 'POST' }),
    getWeeklyReportHistory: () => request('/api/admin/weekly-report/history'),
  },
};
