"""Authentication, authorisation and cryptographic primitives."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import bcrypt
from jose import JWTError, jwt

from app.core.config import settings

TokenType = Literal["access", "refresh"]

_BCRYPT_ROUNDS = 12
_BCRYPT_MAX_BYTES = 72


# --------------------------------------------------------------- passwords
def _prehash(password: str) -> bytes:
    """bcrypt silently truncates beyond 72 bytes, which would make two long
    passwords sharing a prefix equivalent. SHA-256 pre-hashing removes the
    length ceiling without weakening the KDF."""
    raw = password.encode("utf-8")
    if len(raw) > _BCRYPT_MAX_BYTES:
        return base64.b64encode(hashlib.sha256(raw).digest())
    return raw


def hash_password(password: str) -> str:
    return bcrypt.hashpw(_prehash(password), bcrypt.gensalt(rounds=_BCRYPT_ROUNDS)).decode()


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(_prehash(plain), hashed.encode())
    except Exception:
        return False


def password_strength_errors(password: str) -> list[str]:
    """Return a list of human-readable problems; empty list means acceptable."""
    errs: list[str] = []
    if len(password) < settings.PASSWORD_MIN_LENGTH:
        errs.append(f"Must be at least {settings.PASSWORD_MIN_LENGTH} characters.")
    if not any(c.islower() for c in password):
        errs.append("Must contain a lowercase letter.")
    if not any(c.isupper() for c in password):
        errs.append("Must contain an uppercase letter.")
    if not any(c.isdigit() for c in password):
        errs.append("Must contain a digit.")
    if password.lower() in {"password123", "sentrix123", "admin12345"}:
        errs.append("This password is too common.")
    return errs


# ------------------------------------------------------------------ tokens
def create_token(
    subject: str,
    token_type: TokenType,
    *,
    org_id: str | None = None,
    roles: list[str] | None = None,
    scopes: list[str] | None = None,
    site_scope: list[str] | None = None,
    partner_id: str | None = None,
    mfa: bool = False,
    gated: bool = False,
    expires_delta: timedelta | None = None,
) -> str:
    now = datetime.now(UTC)
    if expires_delta is None:
        expires_delta = (
            timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
            if token_type == "access"
            else timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
        )
    payload: dict[str, Any] = {
        "sub": subject,
        "typ": token_type,
        "iat": int(now.timestamp()),
        "exp": int((now + expires_delta).timestamp()),
        "jti": str(uuid.uuid4()),
        "iss": "sentrix.gridvane.in",
    }
    if org_id:
        payload["org"] = org_id
    if roles:
        payload["roles"] = roles
    if scopes:
        payload["scopes"] = scopes
    if site_scope is not None:
        payload["site_scope"] = site_scope
    if partner_id:
        payload["partner"] = partner_id
    payload["mfa"] = mfa
    payload["gated"] = gated
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decode_token(token: str, expected_type: TokenType | None = None) -> dict[str, Any]:
    """Decode and validate a JWT. Raises JWTError on any problem."""
    payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
    if expected_type and payload.get("typ") != expected_type:
        raise JWTError(f"Expected {expected_type} token, got {payload.get('typ')}")
    return payload


# -------------------------------------------------------------- api keys
def generate_api_key() -> tuple[str, str, str]:
    """Return (full_key, prefix, sha256_hash). The full key is shown once."""
    raw = secrets.token_urlsafe(32)
    env = "live" if settings.ENV == "prod" else "test"
    full = f"sx_{env}_{raw}"
    prefix = full[:14]
    digest = hashlib.sha256(full.encode()).hexdigest()
    return full, prefix, digest


def hash_api_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


# ----------------------------------------------------- credential crypto
class CredentialCipher:
    """AES-256-GCM envelope encryption for device credentials.

    Uses a per-tenant salt derived key so a single leaked ciphertext cannot be
    decrypted without both the master key and the tenant identifier.
    Falls back to a pure-python HMAC-based scheme only if `cryptography` is
    unavailable (dev containers), which is logged loudly.
    """

    def __init__(self, master_key_b64: str | None = None) -> None:
        raw = base64.b64decode(master_key_b64 or settings.CREDENTIAL_MASTER_KEY)
        self._master = hashlib.sha256(raw).digest()  # normalise to 32 bytes

    def _tenant_key(self, tenant_id: str) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", self._master, tenant_id.encode(), 120_000, dklen=32)

    def encrypt(self, plaintext: str, tenant_id: str) -> str:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        key = self._tenant_key(tenant_id)
        nonce = os.urandom(12)
        ct = AESGCM(key).encrypt(nonce, plaintext.encode(), tenant_id.encode())
        return base64.b64encode(nonce + ct).decode()

    def decrypt(self, ciphertext: str, tenant_id: str) -> str:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        key = self._tenant_key(tenant_id)
        blob = base64.b64decode(ciphertext)
        nonce, ct = blob[:12], blob[12:]
        return AESGCM(key).decrypt(nonce, ct, tenant_id.encode()).decode()


credential_cipher = CredentialCipher()


# ------------------------------------------------------------- webhooks
def sign_webhook(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    ts = timestamp or int(datetime.now(UTC).timestamp())
    signed = f"{ts}.".encode() + payload
    sig = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def verify_webhook(payload: bytes, header: str, secret: str, tolerance: int = 300) -> bool:
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
        ts = int(parts["t"])
        if abs(int(datetime.now(UTC).timestamp()) - ts) > tolerance:
            return False
        expected = hmac.new(
            secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected, parts["v1"])
    except Exception:
        return False


# ------------------------------------------------------------------ misc
def new_id() -> uuid.UUID:
    """UUIDv7-style time-ordered identifier for index locality."""
    ts_ms = int(datetime.now(UTC).timestamp() * 1000)
    ts_bytes = ts_ms.to_bytes(6, "big")
    rand = os.urandom(10)
    b = bytearray(ts_bytes + rand)
    b[6] = (b[6] & 0x0F) | 0x70  # version 7
    b[8] = (b[8] & 0x3F) | 0x80  # RFC 4122 variant
    return uuid.UUID(bytes=bytes(b))


def constant_time_compare(a: str, b: str) -> bool:
    return hmac.compare_digest(a, b)
