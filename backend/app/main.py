"""
FastAPI application entrypoint for the Myntra AI Shopping Agent backend.

Run locally with:
    uvicorn backend.app.main:app --reload --port 8000
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging
import os

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError

logger = logging.getLogger(__name__)

from backend.app.api.admin import admin_router, support_router
from backend.app.api.auth import router as auth_router
from backend.app.api.cart import router as cart_router
from backend.app.api.chat import router as chat_router
from backend.app.api.notifications import router as notifications_router
from backend.app.api.orders import router as orders_router
from backend.app.api.products import router as products_router
from backend.app.database import check_database_connection
from backend.app.services.bonus_schedulers import (
    start_bonus_schedulers,
    stop_bonus_schedulers,
)
from backend.app.services.imap_reply_watcher import (
    start_imap_watcher_if_configured,
    stop_imap_watcher,
)
from backend.app.utils.exceptions import ShoppingAppError


@asynccontextmanager
async def lifespan(_app: FastAPI):
    start_imap_watcher_if_configured()
    start_bonus_schedulers()
    try:
        yield
    finally:
        stop_bonus_schedulers()
        stop_imap_watcher()


app = FastAPI(
    title="Myntra AI Shopping Agent API",
    description=(
        "Full-stack FastAPI backend with authenticated shopping tools, Gemini AI agent, "
        "MCP server, email automation, and admin monitoring backed by PostgreSQL."
    ),
    version="1.0.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    """Day 7 security hardening: attach standard HTTP security headers to all responses."""
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response

# Allow local Vite dev + production Vercel frontend (APP_BASE_URL / CORS_ORIGINS / *.vercel.app)
_cors_origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:3000",
]
for _extra in (os.getenv("APP_BASE_URL", ""), *os.getenv("CORS_ORIGINS", "").split(",")):
    _cleaned = _extra.strip().rstrip("/")
    if _cleaned and _cleaned not in _cors_origins:
        _cors_origins.append(_cleaned)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_origin_regex=r"https://.*\.vercel\.app",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(ShoppingAppError)
async def shopping_error_handler(_request: Request, exc: ShoppingAppError) -> JSONResponse:
    """Translate domain business exceptions into clean JSON HTTP responses."""
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error_code": exc.error_code,
            "detail": exc.message,
        },
    )


@app.exception_handler(OperationalError)
async def database_unavailable_handler(_request: Request, exc: OperationalError) -> JSONResponse:
    """
    Handle transient PostgreSQL / Supabase DNS or network interruptions cleanly
    with HTTP 503 instead of crashing with a full 500 stack trace.
    """
    logger.warning("Database connection temporarily unavailable: %s", exc.orig or exc)
    return JSONResponse(
        status_code=503,
        content={
            "error_code": "DATABASE_UNAVAILABLE",
            "detail": (
                "Database is temporarily unreachable (check your internet/DNS connection to Supabase) "
                "and try again in a few seconds."
            ),
        },
    )


@app.api_route("/", methods=["GET", "HEAD"], tags=["Health"], summary="API root info")
def root_info() -> dict[str, str]:
    return {
        "service": "Myntra AI Shopping Agent API",
        "status": "ok",
        "health": "/health",
        "docs": "/docs",
    }


@app.get("/health", tags=["Health"], summary="Check API and PostgreSQL health")
def health_check() -> dict[str, str | bool]:
    db_ok = check_database_connection()
    return {
        "status": "ok" if db_ok else "degraded",
        "database_connected": db_ok,
    }


# Register modular API routers
app.include_router(auth_router)
app.include_router(products_router)
app.include_router(cart_router)
app.include_router(orders_router)
app.include_router(chat_router)
app.include_router(notifications_router)
app.include_router(support_router)
app.include_router(admin_router)
