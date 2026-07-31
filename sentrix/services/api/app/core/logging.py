"""Structured logging with request correlation."""

from __future__ import annotations

import logging
import sys
from contextvars import ContextVar
from typing import Any

import structlog

from app.core.config import settings

request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")
org_id_ctx: ContextVar[str] = ContextVar("org_id", default="-")
user_id_ctx: ContextVar[str] = ContextVar("user_id", default="-")

_REDACT_KEYS = {
    "password",
    "secret",
    "token",
    "authorization",
    "api_key",
    "apikey",
    "credential",
    "cred_ciphertext",
    "key_secret",
    "access_token",
    "refresh_token",
    "private_key",
    "otp",
}


def _redact(_logger: Any, _name: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    """Never let a secret reach a log sink."""
    for k in list(event_dict.keys()):
        if any(marker in k.lower() for marker in _REDACT_KEYS):
            event_dict[k] = "***redacted***"
    return event_dict


def _add_context(_logger: Any, _name: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    event_dict["request_id"] = request_id_ctx.get()
    if (org := org_id_ctx.get()) != "-":
        event_dict["org_id"] = org
    if (uid := user_id_ctx.get()) != "-":
        event_dict["user_id"] = uid
    event_dict["service"] = "sentrix-api"
    event_dict["env"] = settings.ENV
    return event_dict


def configure_logging() -> None:
    level = getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO)

    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level)
    for noisy in ("uvicorn.access", "sqlalchemy.engine.Engine", "aiokafka"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        _add_context,
        _redact,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    processors.append(
        structlog.processors.JSONRenderer()
        if settings.LOG_JSON or settings.ENV in ("staging", "prod")
        else structlog.dev.ConsoleRenderer(colors=True)
    )

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str = "sentrix") -> Any:
    return structlog.get_logger(name)
