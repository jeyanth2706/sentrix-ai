"""RFC 9457 Problem Details error model."""

from __future__ import annotations

from typing import Any

from fastapi import Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.logging import get_logger, request_id_ctx

log = get_logger(__name__)
DOCS = "https://docs.gridvane.in/errors"


class SentrixError(Exception):
    """Base application error rendered as RFC 9457 Problem Details."""

    status_code: int = status.HTTP_400_BAD_REQUEST
    code: str = "BAD_REQUEST"
    title: str = "Bad request"

    def __init__(
        self,
        detail: str | None = None,
        *,
        hints: list[str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        self.detail = detail or self.title
        self.hints = hints or []
        self.extra = extra or {}
        super().__init__(self.detail)

    def to_problem(self, instance: str | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {
            "type": f"{DOCS}/{self.code.lower().replace('_', '-')}",
            "title": self.title,
            "status": self.status_code,
            "code": self.code,
            "detail": self.detail,
            "request_id": request_id_ctx.get(),
        }
        if instance:
            body["instance"] = instance
        if self.hints:
            body["hints"] = self.hints
        body.update(self.extra)
        return body


class Unauthenticated(SentrixError):
    status_code = status.HTTP_401_UNAUTHORIZED
    code = "UNAUTHENTICATED"
    title = "Authentication required"


class MFARequired(SentrixError):
    status_code = status.HTTP_401_UNAUTHORIZED
    code = "MFA_REQUIRED"
    title = "Multi-factor authentication required"


class Forbidden(SentrixError):
    status_code = status.HTTP_403_FORBIDDEN
    code = "FORBIDDEN"
    title = "Insufficient permissions"


class CameraRestricted(SentrixError):
    status_code = status.HTTP_403_FORBIDDEN
    code = "CAMERA_RESTRICTED"
    title = "Camera access restricted"


class GatedSkillNotAuthorised(SentrixError):
    status_code = status.HTTP_403_FORBIDDEN
    code = "GATED_SKILL_NOT_AUTHORISED"
    title = "Gated skill not authorised"

    def __init__(self, detail: str | None = None, **kw: Any) -> None:
        super().__init__(
            detail
            or (
                "This skill processes biometric or identifying data and requires a legal "
                "attestation, a completed DPIA, two-person authorisation and recent MFA."
            ),
            hints=[
                "Complete the DPIA at POST /api/v1/compliance/dpia",
                "Record the legal attestation at POST /api/v1/compliance/attestation",
                "Re-authenticate with MFA within the last 15 minutes",
            ],
            **kw,
        )


class NotFound(SentrixError):
    status_code = status.HTTP_404_NOT_FOUND
    code = "NOT_FOUND"
    title = "Resource not found"


class Conflict(SentrixError):
    status_code = status.HTTP_409_CONFLICT
    code = "CONFLICT"
    title = "Conflict"


class ValidationFailed(SentrixError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "VALIDATION_FAILED"
    title = "Validation failed"


class IdempotencyMismatch(SentrixError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "IDEMPOTENCY_MISMATCH"
    title = "Idempotency key reused with a different payload"


class PlanLimitExceeded(SentrixError):
    status_code = status.HTTP_402_PAYMENT_REQUIRED
    code = "PLAN_LIMIT_EXCEEDED"
    title = "Plan limit exceeded"


class RateLimited(SentrixError):
    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    code = "RATE_LIMITED"
    title = "Rate limit exceeded"


class DeviceUnreachable(SentrixError):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "DEVICE_UNREACHABLE"
    title = "Device unreachable"


class CapabilityUnsupported(SentrixError):
    status_code = status.HTTP_501_NOT_IMPLEMENTED
    code = "CAPABILITY_UNSUPPORTED"
    title = "Operation not supported by this device"


class EdgeOffline(SentrixError):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "EDGE_OFFLINE"
    title = "Edge node offline"


class UpstreamError(SentrixError):
    status_code = status.HTTP_502_BAD_GATEWAY
    code = "UPSTREAM_ERROR"
    title = "Upstream service error"


# ------------------------------------------------------------- handlers
async def sentrix_error_handler(request: Request, exc: SentrixError) -> JSONResponse:
    if exc.status_code >= 500:
        log.error("request_failed", code=exc.code, detail=exc.detail, path=request.url.path)
    else:
        log.info("request_rejected", code=exc.code, path=request.url.path)
    return JSONResponse(
        status_code=exc.status_code,
        content=exc.to_problem(instance=request.url.path),
        media_type="application/problem+json",
    )


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = [
        {
            "field": ".".join(str(p) for p in e["loc"][1:]) or str(e["loc"][0]),
            "message": e["msg"],
            "type": e["type"],
        }
        for e in exc.errors()
    ]
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={
            "type": f"{DOCS}/validation-failed",
            "title": "Validation failed",
            "status": 422,
            "code": "VALIDATION_FAILED",
            "detail": f"{len(errors)} field(s) failed validation.",
            "instance": request.url.path,
            "request_id": request_id_ctx.get(),
            "errors": errors,
        },
        media_type="application/problem+json",
    )


async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    log.exception("unhandled_exception", path=request.url.path, error=str(exc))
    return JSONResponse(
        status_code=500,
        content={
            "type": f"{DOCS}/internal",
            "title": "Internal server error",
            "status": 500,
            "code": "INTERNAL_ERROR",
            "detail": "An unexpected error occurred. The incident has been logged.",
            "instance": request.url.path,
            "request_id": request_id_ctx.get(),
        },
        media_type="application/problem+json",
    )
