"""
OpsPilot Enterprise AI Operations Platform - FastAPI Application
"""

import sys
import os
import time
import uuid
import logging
from collections import defaultdict
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.middleware.cors import CORSMiddleware
from app.core.config import settings
from app.core.db import init_system_db, check_db_health
from app.core.logging_config import setup_structured_logging, request_id_var
from app.api import auth, dashboard, chat, approvals, integrations, audit, github_ops, company, dev_inbox

setup_structured_logging(settings.LOG_LEVEL)
logger = logging.getLogger("opspilot.main")
MAX_REQUEST_BODY_BYTES = int(os.getenv("MAX_REQUEST_BODY_BYTES", str(2 * 1024 * 1024)))  # 2 MB
API_RATE_LIMIT_PER_MIN = int(os.getenv("API_RATE_LIMIT_PER_MIN", "300"))
_api_rate_buckets: dict[str, list[float]] = defaultdict(list)
_metrics = {"requests_total": 0, "errors_total": 0, "duration_ms_sum": 0.0}

@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.validate_production_security()
    # Initialize database tables and seed baseline users & connections
    await init_system_db()
    yield

app = FastAPI(
    title=settings.PROJECT_NAME,
    description="Enterprise Agentic AI Platform with FastMCP, PostgreSQL, GitHub, and Mandatory Write Approval",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None if settings.is_production else "/docs",
    redoc_url=None if settings.is_production else "/redoc",
    openapi_url=None if settings.is_production else "/openapi.json",
)

# CORS Middleware - explicitly authorized origins only
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Workspace-Id", "X-Enforce-Separation-Of-Duties"],
)


@app.middleware("http")
async def security_headers_and_guard_middleware(request: Request, call_next):
    req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    tok = request_id_var.set(req_id)
    start_ts = time.perf_counter()

    try:
        # 1. Request body size limit (Content-Length check)
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > MAX_REQUEST_BODY_BYTES:
                    return JSONResponse(
                        status_code=413,
                        content={"detail": "Request payload exceeds maximum allowed size."}
                    )
            except ValueError:
                return JSONResponse(status_code=400, content={"detail": "Invalid Content-Length header."})

        # 2. Bounded per-IP API rate limiting (bypassed during pytest unless explicitly enabled)
        if not os.getenv("PYTEST_CURRENT_TEST"):
            client_ip = request.client.host if request.client else "unknown"
            now = time.monotonic()
            bucket = [t for t in _api_rate_buckets[client_ip] if now - t < 60.0]
            if len(_api_rate_buckets) > 10000:
                _api_rate_buckets.clear()
            if len(bucket) >= API_RATE_LIMIT_PER_MIN:
                _api_rate_buckets[client_ip] = bucket
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Too many requests. Please slow down."}
                )
            bucket.append(now)
            _api_rate_buckets[client_ip] = bucket

        try:
            response = await call_next(request)
        except Exception:
            _metrics["errors_total"] += 1
            logger.exception("Unhandled backend exception", extra={"method": request.method, "path": request.url.path})
            return JSONResponse(
                status_code=500,
                content={"detail": "An internal server error occurred."}
            )

        dur_ms = round((time.perf_counter() - start_ts) * 1000.0, 2)
        _metrics["requests_total"] += 1
        _metrics["duration_ms_sum"] += dur_ms
        if response.status_code >= 500:
            _metrics["errors_total"] += 1

        # 3. OWASP Security Response Headers & Request Correlation
        response.headers["X-Request-ID"] = req_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'self'"
        )
        if settings.is_production:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response
    finally:
        request_id_var.reset(tok)

# Include Routers
app.include_router(auth.router, prefix="/api")
app.include_router(dashboard.router, prefix="/api")
app.include_router(chat.router, prefix="/api")
app.include_router(approvals.router, prefix="/api")
app.include_router(integrations.router, prefix="/api")
app.include_router(audit.router, prefix="/api")
app.include_router(github_ops.router, prefix="/api")
app.include_router(company.router, prefix="/api")
app.include_router(dev_inbox.router, prefix="/api")

@app.get("/health")
async def health_check():
    return {
        "status": "healthy",
        "platform": "OpsPilot",
        "environment": settings.ENVIRONMENT,
        "mcp_active": True
    }


@app.get("/readyz")
async def readiness_check():
    db_ok = await check_db_health()
    if not db_ok:
        raise HTTPException(status_code=503, detail="Database readiness check failed")
    return {
        "status": "ready",
        "database": "connected",
        "environment": settings.ENVIRONMENT,
    }


@app.get("/metrics")
async def metrics_endpoint(request: Request):
    """Prometheus-compatible metrics endpoint (requires METRICS_TOKEN in production)."""
    metrics_token = os.getenv("METRICS_TOKEN", "").strip()
    if settings.is_production or metrics_token:
        auth_hdr = request.headers.get("Authorization", "")
        if not metrics_token or auth_hdr != f"Bearer {metrics_token}":
            raise HTTPException(status_code=403, detail="Forbidden: Valid metrics token required.")
    db_ok = 1 if await check_db_health() else 0
    body = (
        f"# TYPE opspilot_requests_total counter\nopspilot_requests_total {_metrics['requests_total']}\n"
        f"# TYPE opspilot_errors_total counter\nopspilot_errors_total {_metrics['errors_total']}\n"
        f"# TYPE opspilot_request_duration_ms_sum counter\nopspilot_request_duration_ms_sum {_metrics['duration_ms_sum']}\n"
        f"# TYPE opspilot_db_ready gauge\nopspilot_db_ready {db_ok}\n"
    )
    return PlainTextResponse(body, media_type="text/plain; version=0.0.4")

@app.get("/")
async def root():
    return {
        "name": settings.PROJECT_NAME,
        "version": "1.0.0",
        "documentation": "/docs"
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
