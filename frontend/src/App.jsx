import React, { useEffect, useRef, useState } from 'react';
import {
  AlertCircle,
  Bot,
  CheckCircle2,
  Headphones,
  Loader2,
  Send,
  Sparkles,
  User,
  Wrench,
  X,
} from 'lucide-react';
import { api, clearAuthToken, formatINR, getAuthToken } from './api/client';
import AdminDashboard from './components/AdminDashboard';
import AuthPage from './components/AuthPage';
import CartSidebar from './components/CartSidebar';
import Navbar from './components/Navbar';
import OrderConfirmationCard from './components/OrderConfirmationCard';
import OrdersPanel from './components/OrdersPanel';
import ProductCard from './components/ProductCard';
import ProductDetailModal from './components/ProductDetailModal';

const QUICK_PROMPTS = [
  'I need a black formal shirt under 1500.',
  'Show me blue jeans in size 32 under 2500.',
  'Show my cart.',
  'Show my orders.',
];

const WELCOME_MESSAGE = {
  id: 'welcome',
  role: 'assistant',
  text:
    "Hi! I'm your Myntra AI Shopping Assistant. Tell me what you're looking for (category, colour, size, or budget), and I'll search our live PostgreSQL catalog, show real stock, manage your bag, and help you place or track orders safely.",
  products: [],
  toolCalls: [],
};

export default function App() {
  const [authChecking, setAuthChecking] = useState(true);
  const [user, setUser] = useState(null);

  const [sessionId, setSessionId] = useState(null);
  const [messages, setMessages] = useState([WELCOME_MESSAGE]);
  const [activeTicket, setActiveTicket] = useState(null);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);

  const [cart, setCart] = useState(null);
  const [orders, setOrders] = useState([]);
  const [loadingOrders, setLoadingOrders] = useState(false);
  const [pendingCheckout, setPendingCheckout] = useState(null);
  const [activeTab, setActiveTab] = useState('bag'); // 'bag' | 'orders'

  const [detailProduct, setDetailProduct] = useState(null);
  const [addingKey, setAddingKey] = useState(null);
  const [updatingCartItemId, setUpdatingCartItemId] = useState(null);
  const [checkingOut, setCheckingOut] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState(null);

  const chatBottomRef = useRef(null);

  // Restore existing verified JWT session on page load (NEVER auto-login as Aarav Sharma)
  useEffect(() => {
    async function restoreSession() {
      const token = getAuthToken();
      if (!token) {
        setAuthChecking(false);
        return;
      }
      try {
        const me = await api.auth.me();
        setUser(me);
      } catch {
        clearAuthToken();
        setUser(null);
      } finally {
        setAuthChecking(false);
      }
    }
    restoreSession();
  }, []);

  // Load shopper data + restore persistent chat & human support replies when logged in as CUSTOMER
  useEffect(() => {
    if (!user || user.role !== 'CUSTOMER') return;
    async function loadCustomerData() {
      try {
        const [cartData, pendingData, ordersData, latestSession] = await Promise.all([
          api.getCart(),
          api.getPendingCheckout(),
          api.getMyOrders(),
          api.getLatestChatSession().catch(() => null),
        ]);
        setCart(cartData);
        setPendingCheckout(pendingData);
        setOrders(ordersData.orders || []);
        if (latestSession && latestSession.session_id) {
          setSessionId(latestSession.session_id);
          setActiveTicket(latestSession.active_ticket || null);
          if (latestSession.messages && latestSession.messages.length > 0) {
            const restored = latestSession.messages.map((m) => ({
              id: `srv-${m.message_id}`,
              serverMessageId: m.message_id,
              role:
                m.sender_role === 'CUSTOMER'
                  ? 'user'
                  : m.sender_role === 'HUMAN_AGENT'
                  ? 'human_agent'
                  : 'assistant',
              senderName: m.sender_name,
              text: m.message_text,
              createdAt: m.created_at,
            }));
            setMessages([WELCOME_MESSAGE, ...restored]);
          }
        }
      } catch (err) {
        setError(err.message);
      }
    }
    loadCustomerData();
  }, [user]);

  // Live poll for human support agent replies whenever the customer has an active session
  useEffect(() => {
    if (!user || user.role !== 'CUSTOMER' || !sessionId) return;
    const intervalMs = activeTicket && activeTicket.status !== 'RESOLVED' ? 5000 : 15000;
    const timer = setInterval(async () => {
      if (typeof document !== 'undefined' && document.hidden) return;
      try {
        const history = await api.getChatSessionMessages(sessionId);
        if (history.active_ticket) {
          setActiveTicket(history.active_ticket);
        }
        const humanMsgs = (history.messages || []).filter((m) => m.sender_role === 'HUMAN_AGENT');
        if (humanMsgs.length > 0) {
          setMessages((prev) => {
            const existingIds = new Set(prev.map((p) => p.serverMessageId).filter(Boolean));
            const newBubbles = humanMsgs
              .filter((m) => !existingIds.has(m.message_id))
              .map((m) => ({
                id: `srv-${m.message_id}`,
                serverMessageId: m.message_id,
                role: 'human_agent',
                senderName: m.sender_name || 'Human Support Agent',
                text: m.message_text,
                createdAt: m.created_at,
              }));
            return newBubbles.length > 0 ? [...prev, ...newBubbles] : prev;
          });
        }
      } catch {
        // Ignore transient background poll errors
      }
    }, intervalMs);
    return () => clearInterval(timer);
  }, [user, sessionId, activeTicket]);

  useEffect(() => {
    chatBottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, sending]);

  function handleAuthSuccess(loggedInUser) {
    setError(null);
    setSessionId(null);
    setActiveTicket(null);
    setMessages([WELCOME_MESSAGE]);
    setCart(null);
    setOrders([]);
    setPendingCheckout(null);
    setActiveTab('bag');
    setUser(loggedInUser);
  }

  async function handleLogout() {
    try {
      await api.auth.logout();
    } catch {
      // Clear local session even if server token already expired
    }
    clearAuthToken();
    setUser(null);
    setSessionId(null);
    setActiveTicket(null);
    setMessages([WELCOME_MESSAGE]);
    setCart(null);
    setOrders([]);
    setPendingCheckout(null);
    setError(null);
  }

  async function refreshOrders() {
    setLoadingOrders(true);
    try {
      const data = await api.getMyOrders();
      setOrders(data.orders || []);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoadingOrders(false);
    }
  }

  async function handleSendMessage(customText) {
    const text = (customText ?? input).trim();
    if (!text || sending) return;

    setError(null);
    setInput('');
    const userMsg = { id: `u-${Date.now()}`, role: 'user', text };
    setMessages((prev) => [...prev, userMsg]);
    setSending(true);

    try {
      const res = await api.sendChat(text, sessionId);
      setSessionId(res.session_id);

      const botMsg = {
        id: `a-${Date.now()}`,
        role: 'assistant',
        text: res.reply,
        toolCalls: res.tool_calls_made || [],
        products: res.products || [],
        selectedProduct: res.selected_product || null,
        pendingCheckout: res.pending_checkout || null,
        placedOrder: res.placed_order || null,
      };
      setMessages((prev) => [...prev, botMsg]);

      if (res.cart) setCart(res.cart);
      setPendingCheckout(res.pending_checkout || null);
      if (res.support_ticket) {
        setActiveTicket(res.support_ticket);
      }
      if (res.placed_order) {
        refreshOrders();
      }
    } catch (err) {
      setError(err.message);
      setMessages((prev) => [
        ...prev,
        {
          id: `err-${Date.now()}`,
          role: 'assistant',
          text: `Sorry, I ran into an error: ${err.message}`,
          isError: true,
        },
      ]);
    } finally {
      setSending(false);
    }
  }

  async function handleViewDetails(productId) {
    setError(null);
    try {
      const data = await api.getProduct(productId);
      setDetailProduct(data);
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleAddToCart(productId, size, quantity = 1) {
    setError(null);
    const key = `${productId}-${size}`;
    setAddingKey(key);
    try {
      const updatedCart = await api.addToCart(productId, size, quantity);
      setCart(updatedCart);
      setPendingCheckout(null);
      setActiveTab('bag');
    } catch (err) {
      setError(err.message);
    } finally {
      setAddingKey(null);
    }
  }

  async function handleUpdateCartQuantity(cartItemId, newQuantity) {
    setError(null);
    setUpdatingCartItemId(cartItemId);
    try {
      const updatedCart = await api.updateCartItem(cartItemId, newQuantity);
      setCart(updatedCart);
      setPendingCheckout(null);
    } catch (err) {
      setError(err.message);
    } finally {
      setUpdatingCartItemId(null);
    }
  }

  async function handleRemoveCartItem(cartItemId) {
    setError(null);
    setUpdatingCartItemId(cartItemId);
    try {
      const updatedCart = await api.removeCartItem(cartItemId);
      setCart(updatedCart);
      setPendingCheckout(null);
    } catch (err) {
      setError(err.message);
    } finally {
      setUpdatingCartItemId(null);
    }
  }

  async function handleClearCart() {
    setError(null);
    try {
      const updatedCart = await api.clearCart();
      setCart(updatedCart);
      setPendingCheckout(null);
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleCancelCheckout() {
    setError(null);
    try {
      await api.cancelCheckout();
      setPendingCheckout(null);
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleInitiateCheckout() {
    setError(null);
    setCheckingOut(true);
    try {
      const summary = await api.initiateCheckout();
      setPendingCheckout(summary);
    } catch (err) {
      setError(err.message);
    } finally {
      setCheckingOut(false);
    }
  }

  async function handleConfirmAndPlaceOrder(confirmationToken) {
    setError(null);
    setConfirming(true);
    try {
      await api.confirmCheckout(confirmationToken);
      const placed = await api.placeOrder();
      setPendingCheckout(null);

      const [updatedCart, updatedOrders] = await Promise.all([
        api.getCart(),
        api.getMyOrders(),
      ]);
      setCart(updatedCart);
      setOrders(updatedOrders.orders || []);

      setMessages((prev) => [
        ...prev,
        {
          id: `order-${Date.now()}`,
          role: 'assistant',
          text: `Your order #${placed.order_id} has been confirmed and placed for ${formatINR(
            placed.total
          )}! An order confirmation email has been triggered to ${user.email}.`,
          placedOrder: placed,
        },
      ]);
    } catch (err) {
      setError(err.message);
    } finally {
      setConfirming(false);
    }
  }

  async function handleResetChat() {
    if (sessionId) {
      await api.clearChat(sessionId).catch(() => {});
    }
    setSessionId(null);
    setActiveTicket(null);
    setMessages([WELCOME_MESSAGE]);
    setError(null);
  }

  async function handleRequestHumanSupport() {
    setError(null);
    try {
      const ticket = await api.requestHumanSupport(
        'Customer requested live human support assistance from the shopping chat.',
        null,
        sessionId,
        'HIGH'
      );
      if (ticket.session_id && !sessionId) {
        setSessionId(ticket.session_id);
      }
      setActiveTicket(ticket);
      setMessages((prev) => [
        ...prev,
        {
          id: `support-${Date.now()}`,
          role: 'assistant',
          text: `I've sent a short summary of our chat to our Human Support Queue (Ticket #${ticket.ticket_id}, Priority: ${ticket.priority}). A human specialist will reply directly right here in your chat!`,
        },
      ]);
    } catch (err) {
      setError(err.message);
    }
  }

  if (authChecking) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-myntra-surface">
        <div className="inline-flex items-center gap-2 rounded-2xl border border-myntra-border bg-white px-5 py-3 text-sm font-bold text-myntra-ink shadow-sm">
          <Loader2 className="h-4 w-4 animate-spin text-myntra-pink" />
          Verifying session...
        </div>
      </div>
    );
  }

  // Unauthenticated -> Show the 4-Option Authentication Page
  if (!user) {
    return <AuthPage onAuthSuccess={handleAuthSuccess} />;
  }

  return (
    <div className="flex min-h-screen flex-col bg-myntra-surface">
      <Navbar
        user={user}
        cartCount={cart?.total_quantity || 0}
        activeTab={activeTab}
        onSelectTab={setActiveTab}
        onResetChat={handleResetChat}
        onLogout={handleLogout}
      />

      {/* Global Error Banner */}
      {error && (
        <div className="mx-auto mt-3 w-full max-w-7xl px-4 sm:px-6">
          <div className="flex items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-2.5 text-xs font-semibold text-red-700">
            <div className="flex items-center gap-2">
              <AlertCircle className="h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
            <button
              type="button"
              onClick={() => setError(null)}
              className="rounded p-0.5 hover:bg-red-100"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>
      )}

      {/* Role-Based Routing: ADMIN -> Admin Dashboard, CUSTOMER -> Shopping Assistant */}
      {user.role === 'ADMIN' ? (
        <AdminDashboard user={user} onError={setError} />
      ) : (
        <main className="mx-auto grid w-full max-w-7xl flex-1 grid-cols-1 gap-4 p-4 sm:px-6 lg:grid-cols-12">
          {/* Left/Center: AI Chat Studio */}
          <section className="flex h-[calc(100vh-110px)] flex-col overflow-hidden rounded-2xl border border-myntra-border bg-white shadow-sm lg:col-span-8">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-myntra-border bg-myntra-surface/60 px-4 py-2.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="inline-flex items-center gap-1 text-[11px] font-bold uppercase tracking-wider text-myntra-muted">
                  <Sparkles className="h-3.5 w-3.5 text-myntra-pink" />
                  Try asking:
                </span>
                {QUICK_PROMPTS.map((prompt) => (
                  <button
                    key={prompt}
                    type="button"
                    disabled={sending}
                    onClick={() => handleSendMessage(prompt)}
                    className="rounded-full border border-myntra-border bg-white px-3 py-1 text-xs font-medium text-myntra-ink transition hover:border-myntra-pink hover:text-myntra-pink disabled:opacity-50"
                  >
                    {prompt}
                  </button>
                ))}
              </div>
              <button
                type="button"
                onClick={handleRequestHumanSupport}
                className="inline-flex items-center gap-1 rounded-full border border-amber-300 bg-amber-50 px-2.5 py-1 text-[11px] font-bold text-amber-800 transition hover:bg-amber-100"
                title="Escalate to a human support specialist"
              >
                <Headphones className="h-3 w-3" />
                Human Help
              </button>
            </div>

            {/* Active Human Support Banner */}
            {activeTicket && (
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-emerald-200 bg-emerald-50 px-4 py-2 text-xs text-emerald-900">
                <div className="flex items-center gap-2 font-bold">
                  <Headphones className="h-3.5 w-3.5 text-emerald-700" />
                  <span>
                    Human Support Ticket #{activeTicket.ticket_id} • Status: {activeTicket.status}
                    {activeTicket.assigned_agent ? ` • Agent: ${activeTicket.assigned_agent}` : ' • Waiting for agent'}
                  </span>
                </div>
                <span className="text-[11px] text-emerald-700">
                  Live agent replies appear automatically below
                </span>
              </div>
            )}

            {/* Chat Stream */}
            <div className="thin-scrollbar flex-1 space-y-5 overflow-y-auto p-4 sm:p-5">
              {messages.map((msg) => {
                const isUser = msg.role === 'user';
                const isHumanAgent = msg.role === 'human_agent';
                return (
                  <div
                    key={msg.id}
                    className={`flex gap-3 ${isUser ? 'justify-end' : 'justify-start'}`}
                  >
                    {!isUser && (
                      <div
                        className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full ${
                          isHumanAgent
                            ? 'bg-emerald-600 text-white'
                            : 'bg-myntra-blush text-myntra-pink'
                        }`}
                      >
                        {isHumanAgent ? <Headphones className="h-4 w-4" /> : <Bot className="h-4 w-4" />}
                      </div>
                    )}

                    <div
                      className={`max-w-[92%] space-y-3 sm:max-w-[85%] ${
                        isUser ? 'items-end' : 'items-start'
                      }`}
                    >
                      {isHumanAgent && (
                        <div className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2.5 py-0.5 text-[10px] font-extrabold text-emerald-800">
                          <Headphones className="h-3 w-3" />
                          {msg.senderName || 'Human Support Specialist'}
                        </div>
                      )}
                      <div
                        className={`whitespace-pre-wrap rounded-2xl px-4 py-3 text-sm leading-relaxed ${
                          isUser
                            ? 'rounded-tr-sm bg-myntra-pink text-white shadow-sm'
                            : isHumanAgent
                            ? 'rounded-tl-sm border border-emerald-300 bg-emerald-50 text-emerald-950 shadow-sm'
                            : msg.isError
                            ? 'rounded-tl-sm border border-red-200 bg-red-50 text-red-700'
                            : 'rounded-tl-sm border border-myntra-border bg-myntra-surface/70 text-myntra-ink'
                        }`}
                      >
                        {msg.text}
                      </div>

                      {!isUser && msg.toolCalls && msg.toolCalls.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1.5">
                          {msg.toolCalls.map((tool, i) => (
                            <span
                              key={`${tool}-${i}`}
                              className="inline-flex items-center gap-1 rounded-md border border-myntra-border bg-white px-2 py-0.5 text-[10px] font-semibold text-myntra-muted"
                            >
                              <Wrench className="h-2.5 w-2.5 text-myntra-pink" />
                              {tool}
                            </span>
                          ))}
                        </div>
                      )}

                      {msg.products && msg.products.length > 0 && (
                        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                          {msg.products.map((product) => (
                            <ProductCard
                              key={product.product_id}
                              product={product}
                              onViewDetails={handleViewDetails}
                              onAddToCart={handleAddToCart}
                              addingKey={addingKey}
                            />
                          ))}
                        </div>
                      )}

                      {msg.selectedProduct && (
                        <div className="max-w-sm">
                          <ProductCard
                            product={msg.selectedProduct}
                            onViewDetails={handleViewDetails}
                            onAddToCart={handleAddToCart}
                            addingKey={addingKey}
                          />
                        </div>
                      )}

                      {msg.pendingCheckout && !msg.placedOrder && (
                        <OrderConfirmationCard
                          pendingCheckout={msg.pendingCheckout}
                          onConfirmAndPlace={handleConfirmAndPlaceOrder}
                          onCancelCheckout={handleCancelCheckout}
                          confirming={confirming}
                        />
                      )}

                      {msg.placedOrder && (
                        <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-4 text-xs text-emerald-900">
                          <div className="flex items-center gap-2 font-extrabold text-emerald-800">
                            <CheckCircle2 className="h-4 w-4" />
                            Order #{msg.placedOrder.order_id} Confirmed!
                          </div>
                          <p className="mt-1">
                            Total Paid: <strong>{formatINR(msg.placedOrder.total)}</strong> • Status:{' '}
                            <strong>{msg.placedOrder.status}</strong>
                          </p>
                          <p className="mt-0.5 text-emerald-800/80">
                            Delivering to: {msg.placedOrder.delivery_address}
                          </p>
                        </div>
                      )}
                    </div>

                    {isUser && (
                      <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-myntra-ink text-white">
                        <User className="h-4 w-4" />
                      </div>
                    )}
                  </div>
                );
              })}

              {sending && (
                <div className="flex items-center gap-3">
                  <div className="flex h-8 w-8 items-center justify-center rounded-full bg-myntra-blush text-myntra-pink">
                    <Bot className="h-4 w-4" />
                  </div>
                  <div className="inline-flex items-center gap-2 rounded-2xl border border-myntra-border bg-myntra-surface px-4 py-2.5 text-xs font-semibold text-myntra-muted">
                    <Loader2 className="h-3.5 w-3.5 animate-spin text-myntra-pink" />
                    Checking live catalog &amp; stock...
                  </div>
                </div>
              )}
              <div ref={chatBottomRef} />
            </div>

            {/* Chat Input */}
            <form
              onSubmit={(e) => {
                e.preventDefault();
                handleSendMessage();
              }}
              className="border-t border-myntra-border bg-white p-3 sm:p-4"
            >
              <div className="flex items-center gap-2 rounded-xl border border-myntra-border bg-myntra-surface/60 px-3 py-2 focus-within:border-myntra-pink focus-within:bg-white">
                <input
                  type="text"
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  disabled={sending}
                  placeholder='Ask e.g. "I need a black formal shirt, size 40, under 1500 rupees"'
                  className="flex-1 bg-transparent text-sm text-myntra-ink placeholder:text-myntra-muted focus:outline-none"
                />
                <button
                  type="submit"
                  disabled={sending || !input.trim()}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-myntra-pink px-4 py-2 text-xs font-extrabold text-white transition hover:bg-myntra-pinkDark disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <Send className="h-3.5 w-3.5" />
                  Send
                </button>
              </div>
            </form>
          </section>

          {/* Right Sidebar: Shopping Bag / Orders */}
          <aside className="flex h-[calc(100vh-110px)] flex-col overflow-hidden rounded-2xl border border-myntra-border bg-white shadow-sm lg:col-span-4">
            {activeTab === 'bag' ? (
              <CartSidebar
                cart={cart}
                pendingCheckout={pendingCheckout}
                onUpdateQuantity={handleUpdateCartQuantity}
                onRemoveItem={handleRemoveCartItem}
                onClearCart={handleClearCart}
                onInitiateCheckout={handleInitiateCheckout}
                onConfirmAndPlace={handleConfirmAndPlaceOrder}
                onCancelCheckout={handleCancelCheckout}
                checkingOut={checkingOut}
                confirming={confirming}
                updatingCartItemId={updatingCartItemId}
              />
            ) : (
              <OrdersPanel
                orders={orders}
                onRefresh={refreshOrders}
                loading={loadingOrders}
                onError={setError}
              />
            )}
          </aside>
        </main>
      )}

      <ProductDetailModal
        product={detailProduct}
        onClose={() => setDetailProduct(null)}
        onAddToCart={handleAddToCart}
        addingKey={addingKey}
      />
    </div>
  );
}
