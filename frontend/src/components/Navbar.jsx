import React from 'react';
import { LogOut, Package, RotateCcw, Shield, ShoppingBag, Sparkles, User } from 'lucide-react';

export default function Navbar({
  user,
  cartCount,
  activeTab,
  onSelectTab,
  onResetChat,
  onLogout,
}) {
  const isAdmin = user?.role === 'ADMIN';

  return (
    <header className="sticky top-0 z-30 border-b border-myntra-border bg-white shadow-sm">
      <div className="mx-auto flex max-w-7xl items-center justify-between px-4 py-3 sm:px-6">
        {/* Brand */}
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-br from-myntra-pink to-orange-500 text-lg font-black text-white shadow-sm">
            M
          </div>
          <div>
            <div className="flex items-center gap-1.5">
              <h1 className="text-base font-extrabold tracking-tight text-myntra-ink sm:text-lg">
                MYNTRA <span className="text-myntra-pink">AI</span>
              </h1>
              <span
                className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                  isAdmin
                    ? 'bg-myntra-ink text-white'
                    : 'bg-myntra-blush text-myntra-pink'
                }`}
              >
                {isAdmin ? <Shield className="h-3 w-3" /> : <Sparkles className="h-3 w-3" />}
                {isAdmin ? 'Admin Portal' : 'Shopping Assistant'}
              </span>
            </div>
            <p className="hidden text-xs text-myntra-muted sm:block">
              {user?.store_name ? (
                <>
                  <span className="font-bold text-myntra-ink">{user.store_name}</span>
                  <span> • Store #{user.store_id}</span>
                </>
              ) : isAdmin ? (
                'Authenticated Operations, Support Queue & AI Monitoring'
              ) : (
                'Live PostgreSQL Catalog • Verified Stock & Safe Checkout'
              )}
            </p>
          </div>
        </div>

        {/* Role-Specific Actions & Authenticated User Badge */}
        <div className="flex items-center gap-2 sm:gap-3">
          {user && (
            <div
              className="hidden items-center gap-2 rounded-full border border-myntra-border bg-myntra-surface px-3 py-1.5 text-xs md:flex"
              title={`${user.role}: ${user.email}`}
            >
              {isAdmin ? (
                <Shield className="h-3.5 w-3.5 text-myntra-ink" />
              ) : (
                <User className="h-3.5 w-3.5 text-myntra-pink" />
              )}
              <span className="font-semibold text-myntra-ink">{user.name}</span>
              <span className="text-myntra-muted">• {user.email}</span>
            </div>
          )}

          {!isAdmin && (
            <>
              <button
                type="button"
                onClick={onResetChat}
                className="inline-flex items-center gap-1.5 rounded-lg border border-myntra-border bg-white px-2.5 py-1.5 text-xs font-semibold text-myntra-ink transition hover:border-myntra-pink hover:text-myntra-pink"
                title="Start a fresh chat conversation"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                <span className="hidden sm:inline">New Chat</span>
              </button>

              <button
                type="button"
                onClick={() => onSelectTab('bag')}
                className={`relative inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-bold transition ${
                  activeTab === 'bag'
                    ? 'bg-myntra-pink text-white shadow-sm'
                    : 'border border-myntra-border bg-white text-myntra-ink hover:border-myntra-pink'
                }`}
              >
                <ShoppingBag className="h-4 w-4" />
                <span>Bag</span>
                {cartCount > 0 && (
                  <span
                    className={`ml-0.5 rounded-full px-1.5 py-0.5 text-[10px] font-extrabold ${
                      activeTab === 'bag'
                        ? 'bg-white text-myntra-pink'
                        : 'bg-myntra-pink text-white'
                    }`}
                  >
                    {cartCount}
                  </span>
                )}
              </button>

              <button
                type="button"
                onClick={() => onSelectTab('orders')}
                className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-bold transition ${
                  activeTab === 'orders'
                    ? 'bg-myntra-ink text-white shadow-sm'
                    : 'border border-myntra-border bg-white text-myntra-ink hover:border-myntra-ink'
                }`}
              >
                <Package className="h-4 w-4" />
                <span className="hidden sm:inline">Orders</span>
              </button>
            </>
          )}

          <button
            type="button"
            onClick={onLogout}
            className="inline-flex items-center gap-1.5 rounded-lg border border-red-200 bg-red-50 px-3 py-1.5 text-xs font-bold text-red-700 transition hover:bg-red-100"
            title="Securely sign out and revoke session"
          >
            <LogOut className="h-3.5 w-3.5" />
            <span>Logout</span>
          </button>
        </div>
      </div>
    </header>
  );
}
