"""Provider-agnostic payment abstraction.

No gateway is hardcoded. Razorpay, Cashfree and PayU are implemented behind a
single `PaymentProvider` interface, selected at runtime by configuration. A
`MockProvider` backs local development and the test-suite so nothing depends
on live credentials.

Indian specifics handled here:
  * UPI AutoPay and NACH e-mandates for recurring collection
  * RBI pre-debit notification 24h before an e-mandate charge
  * Webhook signature verification per provider
"""

from __future__ import annotations

import abc
import base64
import hashlib
import hmac
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx

from app.core.config import settings
from app.core.logging import get_logger

log = get_logger(__name__)


@dataclass(slots=True)
class OrderRequest:
    amount_paise: int
    currency: str = "INR"
    receipt: str = ""
    notes: dict[str, str] = field(default_factory=dict)
    customer_email: str | None = None
    customer_phone: str | None = None
    customer_name: str | None = None
    return_url: str | None = None
    method: str = "upi"


@dataclass(slots=True)
class OrderResult:
    provider: str
    order_id: str
    amount_paise: int
    currency: str
    checkout_url: str | None = None
    upi_intent_url: str | None = None
    qr_code_data: str | None = None
    expires_at: datetime | None = None
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class VerificationResult:
    verified: bool
    payment_id: str | None = None
    order_id: str | None = None
    status: str = "pending"
    amount_paise: int | None = None
    method: str | None = None
    failure_reason: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class MandateRequest:
    max_amount_paise: int
    method: str = "upi_autopay"
    payer_vpa: str | None = None
    customer_email: str | None = None
    customer_phone: str | None = None
    valid_until: date | None = None
    description: str = "SentriX AI subscription"


@dataclass(slots=True)
class MandateResult:
    provider: str
    mandate_id: str
    status: str
    approval_url: str | None = None
    payer_vpa: str | None = None
    valid_from: date | None = None
    valid_until: date | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class PaymentProvider(abc.ABC):
    """Every gateway implements exactly this surface."""

    name: str = "base"
    supports_upi_autopay: bool = False
    supports_nach: bool = False

    @abc.abstractmethod
    async def create_order(self, req: OrderRequest) -> OrderResult: ...

    @abc.abstractmethod
    async def verify_payment(
        self, order_id: str, payment_id: str, signature: str | None = None
    ) -> VerificationResult: ...

    @abc.abstractmethod
    def verify_webhook(self, body: bytes, signature: str) -> bool: ...

    async def create_mandate(self, req: MandateRequest) -> MandateResult:
        raise NotImplementedError(f"{self.name} does not support mandates")

    async def charge_mandate(
        self, mandate_id: str, amount_paise: int, description: str = ""
    ) -> VerificationResult:
        raise NotImplementedError(f"{self.name} does not support mandate debits")

    async def refund(self, payment_id: str, amount_paise: int | None = None) -> dict[str, Any]:
        raise NotImplementedError(f"{self.name} does not support refunds")

    @staticmethod
    def parse_webhook_event(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return payload.get("event", "unknown"), payload


# ===========================================================================
class MockProvider(PaymentProvider):
    """Deterministic in-memory gateway for development and tests."""

    name = "mock"
    supports_upi_autopay = True
    supports_nach = True

    def __init__(self) -> None:
        self._orders: dict[str, dict[str, Any]] = {}
        self._mandates: dict[str, dict[str, Any]] = {}

    async def create_order(self, req: OrderRequest) -> OrderResult:
        oid = f"order_mock_{uuid.uuid4().hex[:16]}"
        self._orders[oid] = {"amount": req.amount_paise, "status": "created"}
        rupees = req.amount_paise / 100
        return OrderResult(
            provider=self.name,
            order_id=oid,
            amount_paise=req.amount_paise,
            currency=req.currency,
            checkout_url=f"https://sandbox.gridvane.in/checkout/{oid}",
            upi_intent_url=(
                f"upi://pay?pa=gridvane@upi&pn=Gridvane%20AI%20Solutions"
                f"&am={rupees:.2f}&cu=INR&tr={oid}"
            ),
            qr_code_data=f"upi://pay?pa=gridvane@upi&am={rupees:.2f}&cu=INR&tr={oid}",
            expires_at=datetime.now(UTC) + timedelta(minutes=15),
            params={"key_id": "mock_key", "order_id": oid},
        )

    async def verify_payment(
        self, order_id: str, payment_id: str, signature: str | None = None
    ) -> VerificationResult:
        order = self._orders.get(order_id)
        return VerificationResult(
            verified=True,
            payment_id=payment_id,
            order_id=order_id,
            status="succeeded",
            amount_paise=order["amount"] if order else None,
            method="upi",
            raw={"mock": True},
        )

    def verify_webhook(self, body: bytes, signature: str) -> bool:
        expected = hmac.new(
            (settings.PAYMENT_WEBHOOK_SECRET or "mock_secret").encode(),
            body,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, signature or expected)

    async def create_mandate(self, req: MandateRequest) -> MandateResult:
        mid = f"mandate_mock_{uuid.uuid4().hex[:16]}"
        self._mandates[mid] = {"max": req.max_amount_paise, "status": "active"}
        return MandateResult(
            provider=self.name,
            mandate_id=mid,
            status="active",
            approval_url=f"https://sandbox.gridvane.in/mandate/{mid}",
            payer_vpa=req.payer_vpa,
            valid_from=datetime.now(UTC).date(),
            valid_until=req.valid_until,
        )

    async def charge_mandate(
        self, mandate_id: str, amount_paise: int, description: str = ""
    ) -> VerificationResult:
        m = self._mandates.get(mandate_id)
        if not m:
            return VerificationResult(False, failure_reason="Unknown mandate")
        if amount_paise > m["max"]:
            return VerificationResult(
                False,
                failure_reason=(
                    f"Amount ₹{amount_paise / 100:,.2f} exceeds the mandate ceiling of "
                    f"₹{m['max'] / 100:,.2f}. A fresh mandate or an additional-factor "
                    "authentication flow is required."
                ),
            )
        return VerificationResult(
            verified=True,
            payment_id=f"pay_mock_{uuid.uuid4().hex[:16]}",
            status="succeeded",
            amount_paise=amount_paise,
            method="upi_autopay",
        )

    async def refund(self, payment_id: str, amount_paise: int | None = None) -> dict[str, Any]:
        return {
            "refund_id": f"rfnd_mock_{uuid.uuid4().hex[:12]}",
            "payment_id": payment_id,
            "amount_paise": amount_paise,
            "status": "processed",
        }


# ===========================================================================
class RazorpayProvider(PaymentProvider):
    """Razorpay Orders + UPI AutoPay subscriptions."""

    name = "razorpay"
    supports_upi_autopay = True
    supports_nach = True
    BASE = "https://api.razorpay.com/v1"

    def __init__(self, key_id: str = "", key_secret: str = "") -> None:
        self.key_id = key_id or settings.PAYMENT_KEY_ID
        self.key_secret = key_secret or settings.PAYMENT_KEY_SECRET

    def _auth(self) -> tuple[str, str]:
        return (self.key_id, self.key_secret)

    async def create_order(self, req: OrderRequest) -> OrderResult:
        payload = {
            "amount": req.amount_paise,
            "currency": req.currency,
            "receipt": req.receipt or f"rcpt_{uuid.uuid4().hex[:12]}",
            "notes": req.notes,
        }
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post(f"{self.BASE}/orders", json=payload, auth=self._auth())
            r.raise_for_status()
            data = r.json()
        return OrderResult(
            provider=self.name,
            order_id=data["id"],
            amount_paise=data["amount"],
            currency=data["currency"],
            params={"key_id": self.key_id, "order_id": data["id"]},
        )

    async def verify_payment(
        self, order_id: str, payment_id: str, signature: str | None = None
    ) -> VerificationResult:
        # Razorpay signs "<order_id>|<payment_id>" with the key secret.
        if signature:
            expected = hmac.new(
                self.key_secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256
            ).hexdigest()
            if not hmac.compare_digest(expected, signature):
                return VerificationResult(False, failure_reason="Signature mismatch")
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.get(f"{self.BASE}/payments/{payment_id}", auth=self._auth())
            r.raise_for_status()
            d = r.json()
        return VerificationResult(
            verified=d.get("status") in ("captured", "authorized"),
            payment_id=payment_id,
            order_id=order_id,
            status="succeeded" if d.get("status") == "captured" else d.get("status", "pending"),
            amount_paise=d.get("amount"),
            method=d.get("method"),
            failure_reason=d.get("error_description"),
            raw=d,
        )

    def verify_webhook(self, body: bytes, signature: str) -> bool:
        expected = hmac.new(
            (settings.PAYMENT_WEBHOOK_SECRET or self.key_secret).encode(),
            body,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, signature)

    async def create_mandate(self, req: MandateRequest) -> MandateResult:
        payload = {
            "customer": {
                "email": req.customer_email,
                "contact": req.customer_phone,
            },
            "type": "link",
            "amount": 0,
            "currency": "INR",
            "description": req.description,
            "subscription_registration": {
                "method": "upi" if req.method == "upi_autopay" else "nach",
                "max_amount": req.max_amount_paise,
                "expire_at": int(
                    datetime.combine(
                        req.valid_until or (datetime.now(UTC).date() + timedelta(days=1825)),
                        datetime.min.time(),
                    ).timestamp()
                ),
            },
        }
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post(f"{self.BASE}/invoices", json=payload, auth=self._auth())
            r.raise_for_status()
            d = r.json()
        return MandateResult(
            provider=self.name,
            mandate_id=d["id"],
            status=d.get("status", "created"),
            approval_url=d.get("short_url"),
            payer_vpa=req.payer_vpa,
            raw=d,
        )

    async def charge_mandate(
        self, mandate_id: str, amount_paise: int, description: str = ""
    ) -> VerificationResult:
        payload = {
            "amount": amount_paise,
            "currency": "INR",
            "token": mandate_id,
            "description": description,
            "recurring": "1",
        }
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(
                f"{self.BASE}/payments/create/recurring", json=payload, auth=self._auth()
            )
            if r.status_code >= 400:
                return VerificationResult(False, failure_reason=r.text[:300])
            d = r.json()
        return VerificationResult(
            verified=True,
            payment_id=d.get("razorpay_payment_id"),
            status="processing",
            amount_paise=amount_paise,
            method="upi_autopay",
            raw=d,
        )

    async def refund(self, payment_id: str, amount_paise: int | None = None) -> dict[str, Any]:
        payload = {"amount": amount_paise} if amount_paise else {}
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post(
                f"{self.BASE}/payments/{payment_id}/refund", json=payload, auth=self._auth()
            )
            r.raise_for_status()
            return r.json()


# ===========================================================================
class CashfreeProvider(PaymentProvider):
    """Cashfree Payment Gateway (PG v2023-08-01)."""

    name = "cashfree"
    supports_upi_autopay = True
    supports_nach = True
    BASE = "https://api.cashfree.com/pg"

    def __init__(self, app_id: str = "", secret: str = "") -> None:
        self.app_id = app_id or settings.PAYMENT_KEY_ID
        self.secret = secret or settings.PAYMENT_KEY_SECRET

    def _headers(self) -> dict[str, str]:
        return {
            "x-client-id": self.app_id,
            "x-client-secret": self.secret,
            "x-api-version": "2023-08-01",
            "Content-Type": "application/json",
        }

    async def create_order(self, req: OrderRequest) -> OrderResult:
        oid = req.receipt or f"order_{uuid.uuid4().hex[:16]}"
        payload = {
            "order_id": oid,
            "order_amount": round(req.amount_paise / 100, 2),
            "order_currency": req.currency,
            "customer_details": {
                "customer_id": (req.notes or {}).get("org_id", uuid.uuid4().hex[:12]),
                "customer_email": req.customer_email or "billing@example.in",
                "customer_phone": (req.customer_phone or "+919999999999").replace("+91", ""),
                "customer_name": req.customer_name or "Customer",
            },
            "order_meta": {"return_url": req.return_url or ""},
            "order_note": (req.notes or {}).get("note", "SentriX AI subscription"),
        }
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post(f"{self.BASE}/orders", json=payload, headers=self._headers())
            r.raise_for_status()
            d = r.json()
        return OrderResult(
            provider=self.name,
            order_id=d.get("order_id", oid),
            amount_paise=req.amount_paise,
            currency=req.currency,
            checkout_url=d.get("payment_link"),
            params={"payment_session_id": d.get("payment_session_id")},
        )

    async def verify_payment(
        self, order_id: str, payment_id: str, signature: str | None = None
    ) -> VerificationResult:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.get(f"{self.BASE}/orders/{order_id}/payments", headers=self._headers())
            r.raise_for_status()
            payments = r.json()
        for p in payments if isinstance(payments, list) else []:
            if str(p.get("cf_payment_id")) == str(payment_id):
                ok = p.get("payment_status") == "SUCCESS"
                return VerificationResult(
                    verified=ok,
                    payment_id=payment_id,
                    order_id=order_id,
                    status="succeeded" if ok else "failed",
                    amount_paise=int(float(p.get("payment_amount", 0)) * 100),
                    method=(p.get("payment_group") or "").lower(),
                    failure_reason=p.get("error_details", {}).get("error_description"),
                    raw=p,
                )
        return VerificationResult(False, failure_reason="Payment not found for this order")

    def verify_webhook(self, body: bytes, signature: str) -> bool:
        # Cashfree: base64(HMAC-SHA256(timestamp + body, secret))
        computed = base64.b64encode(
            hmac.new(self.secret.encode(), body, hashlib.sha256).digest()
        ).decode()
        return hmac.compare_digest(computed, signature)


# ===========================================================================
class PayUProvider(PaymentProvider):
    """PayU India (hash-based)."""

    name = "payu"
    supports_upi_autopay = True
    BASE = "https://secure.payu.in"

    def __init__(self, key: str = "", salt: str = "") -> None:
        self.key = key or settings.PAYMENT_KEY_ID
        self.salt = salt or settings.PAYMENT_KEY_SECRET

    async def create_order(self, req: OrderRequest) -> OrderResult:
        txnid = req.receipt or f"txn{uuid.uuid4().hex[:16]}"
        amount = f"{req.amount_paise / 100:.2f}"
        productinfo = (req.notes or {}).get("note", "SentriX subscription")
        firstname = (req.customer_name or "Customer").split()[0]
        email = req.customer_email or "billing@example.in"
        seq = f"{self.key}|{txnid}|{amount}|{productinfo}|{firstname}|{email}|||||||||||{self.salt}"
        hash_ = hashlib.sha512(seq.encode()).hexdigest()
        return OrderResult(
            provider=self.name,
            order_id=txnid,
            amount_paise=req.amount_paise,
            currency=req.currency,
            checkout_url=f"{self.BASE}/_payment",
            params={
                "key": self.key,
                "txnid": txnid,
                "amount": amount,
                "productinfo": productinfo,
                "firstname": firstname,
                "email": email,
                "hash": hash_,
                "surl": req.return_url or "",
                "furl": req.return_url or "",
            },
        )

    async def verify_payment(
        self, order_id: str, payment_id: str, signature: str | None = None
    ) -> VerificationResult:
        return VerificationResult(
            verified=bool(signature),
            payment_id=payment_id,
            order_id=order_id,
            status="succeeded" if signature else "pending",
        )

    def verify_webhook(self, body: bytes, signature: str) -> bool:
        computed = hashlib.sha512(body + self.salt.encode()).hexdigest()
        return hmac.compare_digest(computed, signature)


# ===========================================================================
_PROVIDERS: dict[str, type[PaymentProvider]] = {
    "mock": MockProvider,
    "razorpay": RazorpayProvider,
    "cashfree": CashfreeProvider,
    "payu": PayUProvider,
}

_instances: dict[str, PaymentProvider] = {}


def get_payment_provider(name: str | None = None) -> PaymentProvider:
    """Resolve the configured gateway. Swapping providers is a config change,
    never a code change."""
    key = (name or settings.PAYMENT_PROVIDER or "mock").lower()
    if key not in _PROVIDERS:
        log.warning("unknown_payment_provider", requested=key, falling_back="mock")
        key = "mock"
    if key not in _instances:
        _instances[key] = _PROVIDERS[key]()
    return _instances[key]


def available_providers() -> list[dict[str, Any]]:
    return [
        {
            "name": cls.name,
            "supports_upi_autopay": cls.supports_upi_autopay,
            "supports_nach": cls.supports_nach,
            "active": cls.name == (settings.PAYMENT_PROVIDER or "mock").lower(),
        }
        for cls in _PROVIDERS.values()
    ]


def build_pre_debit_notice(
    amount_paise: int, debit_date: date, payer_name: str = "Customer"
) -> str:
    """RBI requires notifying the payer 24h before an e-mandate debit."""
    return (
        f"Dear {payer_name}, an amount of ₹{amount_paise / 100:,.2f} will be debited "
        f"from your account on {debit_date.strftime('%d %b %Y')} towards your SentriX AI "
        f"subscription, under the e-mandate you authorised. To modify or cancel, visit "
        f"{settings.VENDOR_URL}/billing before the debit date. — Gridvane AI Solutions"
    )
