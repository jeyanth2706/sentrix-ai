"""Application configuration.

All settings are environment-driven (12-factor). Defaults are safe for local
development; production values are injected via Kubernetes secrets.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", case_sensitive=False
    )

    # ---------------------------------------------------------------- app
    PROJECT_NAME: str = "SentriX AI"
    VENDOR: str = "Gridvane AI Solutions"
    VENDOR_URL: str = "https://gridvane.in"
    API_V1_PREFIX: str = "/api/v1"
    ENV: Literal["local", "dev", "staging", "prod"] = "local"
    DEBUG: bool = True
    LOG_LEVEL: str = "INFO"
    LOG_JSON: bool = False

    # ------------------------------------------------------------ security
    SECRET_KEY: str = "dev-secret-change-me-in-production-please-0123456789"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    REFRESH_TOKEN_EXPIRE_DAYS: int = 30
    JWT_ALGORITHM: str = "HS256"
    PASSWORD_MIN_LENGTH: int = 10
    MAX_LOGIN_ATTEMPTS: int = 5
    LOCKOUT_MINUTES: int = 15

    # AES-256 key for device-credential envelope encryption (base64, 32 bytes).
    # In production this is fetched from KMS, never from env.
    CREDENTIAL_MASTER_KEY: str = "c2VudHJpeC1kZXYtbWFzdGVyLWtleS0zMi1ieXRlcyEh"

    # --------------------------------------------------------------- cors
    CORS_ORIGINS: list[str] = ["http://localhost:3000", "http://localhost:8080"]

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def _split_origins(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.startswith("["):
            return [i.strip() for i in v.split(",") if i.strip()]
        return v

    # ----------------------------------------------------------- database
    POSTGRES_USER: str = "sentrix"
    POSTGRES_PASSWORD: str = "sentrix"
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "sentrix"
    DATABASE_URL: str | None = None
    DB_POOL_SIZE: int = 20
    DB_MAX_OVERFLOW: int = 10
    DB_ECHO: bool = False

    @property
    def sqlalchemy_dsn(self) -> str:
        if self.DATABASE_URL:
            return self.DATABASE_URL
        return (
            f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    @property
    def alembic_dsn(self) -> str:
        """Sync DSN for migrations."""
        return self.sqlalchemy_dsn.replace("+asyncpg", "").replace("+aiosqlite", "")

    # -------------------------------------------------------------- redis
    REDIS_URL: str = "redis://localhost:6379/0"
    CACHE_TTL_SECONDS: int = 300
    # Shared state (discovery jobs, edge command queues, rate-limit windows)
    # uses Redis when this is on, and an in-process store otherwise so local
    # dev and the test suite stay dependency-free. Deployments must enable it:
    # with more than one API replica, in-process state is a correctness bug.
    REDIS_ENABLED: bool = False
    DISCOVERY_JOB_TTL_SECONDS: int = 3600

    # -------------------------------------------------------------- kafka
    KAFKA_BOOTSTRAP_SERVERS: str = "localhost:9092"
    KAFKA_TOPIC_EVENTS: str = "sentrix.events"
    KAFKA_TOPIC_TELEMETRY: str = "sentrix.telemetry"
    KAFKA_ENABLED: bool = False

    # ------------------------------------------------------- object store
    S3_ENDPOINT: str = "http://localhost:9000"
    S3_ACCESS_KEY: str = "minioadmin"
    S3_SECRET_KEY: str = "minioadmin"
    S3_BUCKET_MEDIA: str = "sentrix-media"
    S3_REGION: str = "ap-south-1"
    S3_USE_SSL: bool = False
    MEDIA_URL_TTL_SECONDS: int = 900

    # ----------------------------------------------------------- ai layer
    AI_SERVICE_URL: str = "http://localhost:8100"
    AI_REQUEST_TIMEOUT: int = 30
    LLM_PROVIDER: Literal["stub", "openai", "anthropic", "selfhost"] = "stub"
    LLM_API_KEY: str = ""
    LLM_MODEL: str = "gpt-4o-mini"
    LLM_BASE_URL: str = ""

    # ------------------------------------------------------------ billing
    # Provider-agnostic. Adapters resolve at runtime — never hardcode one.
    PAYMENT_PROVIDER: Literal["mock", "razorpay", "cashfree", "payu"] = "mock"
    PAYMENT_KEY_ID: str = ""
    PAYMENT_KEY_SECRET: str = ""
    PAYMENT_WEBHOOK_SECRET: str = ""
    GST_RATE: float = 18.0
    GST_SAC_CODE: str = "998434"
    SUPPLIER_GSTIN: str = "33AABCG1234A1Z5"
    SUPPLIER_STATE: str = "TN"
    CURRENCY: str = "INR"

    # ------------------------------------------------------ notifications
    SMS_PROVIDER: Literal["mock", "msg91", "gupshup", "twilio"] = "mock"
    SMS_API_KEY: str = ""
    SMS_SENDER_ID: str = "GRDVAN"
    SMS_DLT_ENTITY_ID: str = ""
    WHATSAPP_PROVIDER: Literal["mock", "gupshup", "meta"] = "mock"
    WHATSAPP_API_KEY: str = ""
    SMTP_HOST: str = "localhost"
    SMTP_PORT: int = 1025
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = "no-reply@gridvane.in"
    FCM_CREDENTIALS_JSON: str = ""

    # ------------------------------------------------------------- limits
    RATE_LIMIT_DEFAULT_PER_MIN: int = 600
    RATE_LIMIT_AUTH_PER_MIN: int = 20
    RATE_LIMIT_SEARCH_PER_MIN: int = 60
    MAX_UPLOAD_MB: int = 512

    # ---------------------------------------------------------- compliance
    DATA_REGION: str = "ap-south-1"
    DEFAULT_RETENTION_DAYS_CLIP: int = 90
    DEFAULT_RETENTION_DAYS_VIDEO: int = 30
    DEFAULT_RETENTION_DAYS_EVENT: int = 365
    DEFAULT_RETENTION_DAYS_AUDIT: int = 1095
    DPDP_BREACH_NOTIFY_HOURS: int = 72
    ALLOW_CROSS_BORDER_DEFAULT: bool = False

    # ------------------------------------------------------------ tenancy
    DEFAULT_TIMEZONE: str = "Asia/Kolkata"
    DEFAULT_LANGUAGE: str = "en"
    SUPPORTED_LANGUAGES: list[str] = ["en", "ta", "hi", "te", "kn", "ml", "mr", "bn"]

    @field_validator("SUPPORTED_LANGUAGES", mode="before")
    @classmethod
    def _split_langs(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.startswith("["):
            return [i.strip() for i in v.split(",") if i.strip()]
        return v

    # -------------------------------------------------------- observability
    METRICS_ENABLED: bool = True
    TRACING_ENABLED: bool = False
    OTEL_EXPORTER_OTLP_ENDPOINT: str = ""

    ALERT_BUDGET_PER_CAMERA_DAY: int = Field(
        default=40,
        description="Hard cap on alerts per camera per day. Guards against alert fatigue.",
    )

    # ------------------------------------------------- correlation / incidents
    INCIDENT_CORRELATION_WINDOW_SECONDS: int = Field(
        default=300,
        ge=0,
        le=86_400,
        description=(
            "How long an open incident keeps absorbing further events from the same "
            "camera and skill. Five minutes matches how an operator perceives one "
            "continuous occurrence; beyond that it reads as a separate visit."
        ),
    )
    INCIDENT_CROSS_CAMERA_WINDOW_SECONDS: int = Field(
        default=120,
        ge=0,
        le=86_400,
        description=(
            "Tighter window for merging the same skill firing on a different camera "
            "at the same site — one person walking past three cameras is one incident."
        ),
    )
    INCIDENT_MIN_SEVERITY: str = Field(
        default="low",
        description=(
            "Lowest severity that may open an incident. Informational detections are "
            "still stored and indexed, they simply do not raise an actionable item."
        ),
    )

    # ------------------------------------------------------------ delivery
    NOTIFICATION_MAX_ATTEMPTS: int = Field(default=5, ge=1, le=10)
    NOTIFICATION_RETRY_BASE_SECONDS: int = Field(
        default=30,
        ge=1,
        description="Exponential backoff base: base * 2**(attempt-1), plus jitter.",
    )
    NOTIFICATION_RETRY_MAX_SECONDS: int = Field(default=3600, ge=1)
    NOTIFICATION_DELIVERY_TIMEOUT_SECONDS: int = Field(default=10, ge=1, le=120)
    WEBHOOK_REQUIRE_HTTPS: bool = Field(
        default=True,
        description="Reject plaintext webhook targets. Disabled only for local dev.",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
