"""SentriX AI — API service entrypoint.

Product of Gridvane AI Solutions (https://gridvane.in).
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.api.v1.router import api_router
from app.core.config import settings
from app.core.database import dispose_engine
from app.core.exceptions import (
    SentrixError,
    sentrix_error_handler,
    unhandled_error_handler,
    validation_error_handler,
)
from app.core.logging import configure_logging, get_logger, request_id_ctx

configure_logging()
log = get_logger("sentrix.api")

try:  # metrics are optional so the service still boots without the dep
    from prometheus_client import (
        CONTENT_TYPE_LATEST,
        Counter,
        Histogram,
        generate_latest,
    )

    REQUESTS = Counter(
        "sentrix_http_requests_total",
        "HTTP requests",
        ["method", "path", "status"],
    )
    LATENCY = Histogram(
        "sentrix_http_request_duration_seconds",
        "Request latency",
        ["method", "path"],
        buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
    )
    _METRICS = True
except Exception:  # pragma: no cover
    _METRICS = False


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    log.info(
        "startup",
        service=settings.PROJECT_NAME,
        vendor=settings.VENDOR,
        env=settings.ENV,
        region=settings.DATA_REGION,
        payment_provider=settings.PAYMENT_PROVIDER,
        languages=settings.SUPPORTED_LANGUAGES,
    )
    from app.adapters import registry
    from app.core.shared_state import get_store, reset_store

    log.info("adapters_loaded", count=len(registry.all()))
    log.info("shared_state_ready", backend=get_store().backend)
    yield
    await reset_store()
    await dispose_engine()
    log.info("shutdown")


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Correlation id, timing, and structured access logging."""

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        rid = request.headers.get("X-Request-Id") or str(uuid.uuid4())
        request_id_ctx.set(rid)
        started = time.perf_counter()

        try:
            response = await call_next(request)
        except Exception:
            elapsed = time.perf_counter() - started
            log.exception(
                "request_error",
                method=request.method,
                path=request.url.path,
                duration_ms=round(elapsed * 1000, 2),
            )
            raise

        elapsed = time.perf_counter() - started
        response.headers["X-Request-Id"] = rid
        response.headers["X-Response-Time-Ms"] = f"{elapsed * 1000:.1f}"

        route = request.scope.get("route")
        path_template = getattr(route, "path", request.url.path)

        if _METRICS and not request.url.path.startswith("/metrics"):
            REQUESTS.labels(request.method, path_template, response.status_code).inc()
            LATENCY.labels(request.method, path_template).observe(elapsed)

        if not request.url.path.startswith(("/health", "/metrics", "/live", "/ready")):
            log.info(
                "request",
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                duration_ms=round(elapsed * 1000, 2),
            )
        return response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy", "geolocation=(), microphone=(), camera=()"
        )
        if settings.ENV in ("staging", "prod"):
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains; preload",
            )
        return response


DESCRIPTION = """
**SentriX AI** — the AI Surveillance Operating System for India.
A product of **Gridvane AI Solutions** ([gridvane.in](https://gridvane.in)).

SentriX is not a camera viewer. It is an intelligence layer that sits on top of
the CCTV infrastructure a business already owns — any brand, any age — and turns
ordinary cameras into an intelligent security system.

### Core concepts
* **Site** — a physical location, and the billing anchor.
* **Device** — an NVR / DVR / IP camera reached through a UDAL adapter.
* **Channel** — a single video stream. A 16-channel NVR is 1 device, 16 channels.
* **Skill** — a deployable analytic. Enabling one makes a channel an *AI channel*,
  which is the primary billing meter.
* **Event → Incident** — a structured detection, and the correlated, actionable
  item it may escalate into.

### Design commitments
* **Tenancy is implicit in the token.** No `org_id` appears in any path.
* **Open standards first.** ONVIF and RTSP are the guaranteed floor; vendor SDKs
  are enrichment and never a dependency.
* **Gated skills are off by default.** Face recognition, ANPR and weapon detection
  require a legal attestation, a two-person DPIA and recent MFA.
* **Data stays in India** unless an organisation explicitly opts out.
"""

app = FastAPI(
    title=settings.PROJECT_NAME,
    description=DESCRIPTION,
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    lifespan=lifespan,
    contact={"name": settings.VENDOR, "url": settings.VENDOR_URL},
    license_info={"name": "Proprietary — Gridvane AI Solutions"},
    servers=[
        {"url": "https://api.sentrix.gridvane.in", "description": "Production (India)"},
        {"url": "https://sandbox.sentrix.gridvane.in", "description": "Sandbox"},
        {"url": "http://localhost:8000", "description": "Local"},
    ],
)

app.add_middleware(RequestContextMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-Id", "X-Response-Time-Ms", "RateLimit-Remaining"],
)

app.add_exception_handler(SentrixError, sentrix_error_handler)
app.add_exception_handler(RequestValidationError, validation_error_handler)
app.add_exception_handler(Exception, unhandled_error_handler)

app.include_router(api_router, prefix=settings.API_V1_PREFIX)


@app.get("/", tags=["meta"], summary="Service banner")
async def root() -> dict[str, object]:
    return {
        "service": settings.PROJECT_NAME,
        "vendor": settings.VENDOR,
        "website": settings.VENDOR_URL,
        "version": "1.0.0",
        "tagline": "The camera is the sensor. The intelligence is the product.",
        "docs": "/docs",
        "api": settings.API_V1_PREFIX,
        "data_region": settings.DATA_REGION,
        "languages": settings.SUPPORTED_LANGUAGES,
    }


@app.get("/health", tags=["meta"], summary="Liveness + dependency check")
async def health() -> dict[str, object]:
    from sqlalchemy import text

    from app.core.database import SessionLocal

    checks: dict[str, str] = {}
    healthy = True
    try:
        async with SessionLocal() as s:
            await s.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:
        checks["database"] = f"error: {str(exc)[:120]}"
        healthy = False

    return {
        "status": "healthy" if healthy else "degraded",
        "service": settings.PROJECT_NAME,
        "version": "1.0.0",
        "env": settings.ENV,
        "checks": checks,
    }


@app.get("/live", tags=["meta"], include_in_schema=False)
async def live() -> dict[str, str]:
    return {"status": "alive"}


@app.get("/ready", tags=["meta"], include_in_schema=False)
async def ready() -> Response:
    from sqlalchemy import text

    from app.core.database import SessionLocal

    try:
        async with SessionLocal() as s:
            await s.execute(text("SELECT 1"))
        return JSONResponse({"status": "ready"})
    except Exception as exc:
        return JSONResponse({"status": "not_ready", "error": str(exc)[:120]}, status_code=503)


if _METRICS and settings.METRICS_ENABLED:

    @app.get("/metrics", tags=["meta"], include_in_schema=False)
    async def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/.well-known/security.txt", include_in_schema=False)
async def security_txt() -> PlainTextResponse:
    return PlainTextResponse(
        "Contact: mailto:security@gridvane.in\n"
        "Preferred-Languages: en, ta, hi\n"
        f"Canonical: {settings.VENDOR_URL}/.well-known/security.txt\n"
        "Policy: https://gridvane.in/security/disclosure\n"
    )
