"""Shared schema primitives: pagination, money, India-specific validators."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Annotated, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

T = TypeVar("T")

GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")
PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]{1}$")
INDIAN_PHONE_RE = re.compile(r"^\+91[6-9][0-9]{9}$")
PINCODE_RE = re.compile(r"^[1-9][0-9]{5}$")

# GST state codes → state abbreviations (needed for CGST/SGST vs IGST)
GST_STATE_CODES: dict[str, str] = {
    "01": "JK",
    "02": "HP",
    "03": "PB",
    "04": "CH",
    "05": "UK",
    "06": "HR",
    "07": "DL",
    "08": "RJ",
    "09": "UP",
    "10": "BR",
    "11": "SK",
    "12": "AR",
    "13": "NL",
    "14": "MN",
    "15": "MZ",
    "16": "TR",
    "17": "ML",
    "18": "AS",
    "19": "WB",
    "20": "JH",
    "21": "OR",
    "22": "CT",
    "23": "MP",
    "24": "GJ",
    "26": "DH",
    "27": "MH",
    "28": "AP",
    "29": "KA",
    "30": "GA",
    "31": "LD",
    "32": "KL",
    "33": "TN",
    "34": "PY",
    "35": "AN",
    "36": "TG",
    "37": "AD",
    "38": "LA",
    "97": "OT",
}


class SentrixModel(BaseModel):
    model_config = ConfigDict(
        from_attributes=True,
        populate_by_name=True,
        str_strip_whitespace=True,
        use_enum_values=True,
    )


class Page(SentrixModel, Generic[T]):
    """Cursor pagination. Offset pagination is never used — event tables are
    too large and too write-heavy for stable offsets."""

    data: list[T]
    next_cursor: str | None = None
    has_more: bool = False
    total: int | None = Field(
        default=None, description="Only populated when explicitly requested; counts are expensive."
    )


class PaginationParams(SentrixModel):
    cursor: str | None = None
    limit: int = Field(default=50, ge=1, le=200)


class Money(SentrixModel):
    """Currency is always stored and transported in paise (integer)."""

    paise: int = Field(ge=0)
    currency: str = "INR"

    @property
    def rupees(self) -> float:
        return self.paise / 100

    def formatted(self) -> str:
        return f"₹{self.paise / 100:,.2f}"

    @classmethod
    def from_rupees(cls, rupees: float, currency: str = "INR") -> Money:
        return cls(paise=round(rupees * 100), currency=currency)


class IndianAddress(SentrixModel):
    line1: str = Field(max_length=255)
    line2: str | None = Field(default=None, max_length=255)
    city: str = Field(max_length=128)
    state: str = Field(min_length=2, max_length=2, description="Two-letter state code, e.g. TN")
    pincode: str
    country: str = "IN"
    landmark: str | None = Field(default=None, max_length=255)

    @field_validator("pincode")
    @classmethod
    def _pincode(cls, v: str) -> str:
        if not PINCODE_RE.match(v):
            raise ValueError("Pincode must be 6 digits and cannot start with 0")
        return v

    @field_validator("state")
    @classmethod
    def _state(cls, v: str) -> str:
        v = v.upper()
        if v not in set(GST_STATE_CODES.values()):
            raise ValueError(f"Unknown state code '{v}'")
        return v


class GeoPoint(SentrixModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class HealthComponents(SentrixModel):
    availability: int = Field(ge=0, le=100)
    recording: int = Field(ge=0, le=100)
    image_quality: int = Field(ge=0, le=100)
    storage: int = Field(ge=0, le=100)
    network: int = Field(ge=0, le=100)
    security: int = Field(ge=0, le=100)


class HealthScore(SentrixModel):
    score: int = Field(ge=0, le=100)
    grade: str = Field(pattern="^[ABCDF]$")
    components: HealthComponents | None = None
    updated_at: datetime | None = None
    weakest_component: str | None = None


class ProblemDetail(SentrixModel):
    """RFC 9457."""

    type: str
    title: str
    status: int
    code: str
    detail: str
    instance: str | None = None
    request_id: str | None = None
    hints: list[str] = Field(default_factory=list)


class OkResponse(SentrixModel):
    ok: bool = True
    message: str | None = None


class JobAccepted(SentrixModel):
    job_id: uuid.UUID
    status: str = "accepted"
    poll_url: str


# --------------------------------------------------------------- validators
def validate_gstin(v: str | None) -> str | None:
    if v is None or v == "":
        return None
    v = v.upper().strip()
    if not GSTIN_RE.match(v):
        raise ValueError(
            "Invalid GSTIN. Expected 15 characters: 2-digit state code, 10-char PAN, "
            "entity digit, 'Z', checksum."
        )
    if v[:2] not in GST_STATE_CODES:
        raise ValueError(f"Invalid GST state code '{v[:2]}'")
    return v


def validate_pan(v: str | None) -> str | None:
    if v is None or v == "":
        return None
    v = v.upper().strip()
    if not PAN_RE.match(v):
        raise ValueError("Invalid PAN. Expected format AAAAA9999A.")
    return v


def validate_indian_phone(v: str | None) -> str | None:
    """Normalise to E.164 (+91XXXXXXXXXX). Indian mobiles start 6–9."""
    if v is None or v == "":
        return None
    digits = re.sub(r"[^\d+]", "", v.strip())
    if digits.startswith("+91"):
        candidate = digits
    elif digits.startswith("91") and len(digits) == 12:
        candidate = f"+{digits}"
    elif digits.startswith("0") and len(digits) == 11:
        candidate = f"+91{digits[1:]}"
    elif len(digits) == 10:
        candidate = f"+91{digits}"
    else:
        candidate = digits if digits.startswith("+") else f"+91{digits}"

    if not INDIAN_PHONE_RE.match(candidate):
        raise ValueError("Invalid Indian mobile number. Expected 10 digits starting 6, 7, 8 or 9.")
    return candidate


def state_from_gstin(gstin: str | None) -> str | None:
    if not gstin or len(gstin) < 2:
        return None
    return GST_STATE_CODES.get(gstin[:2])


GSTIN = Annotated[str, Field(pattern=GSTIN_RE.pattern)]
PAN = Annotated[str, Field(pattern=PAN_RE.pattern)]
IndianPhone = Annotated[str, Field(pattern=INDIAN_PHONE_RE.pattern)]
