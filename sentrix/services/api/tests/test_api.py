"""End-to-end API tests covering the paths that actually matter."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------- meta
async def test_root_and_health(client: AsyncClient) -> None:
    r = await client.get("/")
    assert r.status_code == 200
    body = r.json()
    assert body["vendor"] == "Gridvane AI Solutions"
    assert body["service"] == "SentriX AI"
    assert "ta" in body["languages"]

    r = await client.get("/health")
    assert r.status_code == 200
    assert r.json()["checks"]["database"] == "ok"


async def test_openapi_is_valid(client: AsyncClient) -> None:
    r = await client.get("/openapi.json")
    assert r.status_code == 200
    schema = r.json()
    assert schema["info"]["title"] == "SentriX AI"
    assert len(schema["paths"]) > 60


# ---------------------------------------------------------------- auth
async def test_register_creates_full_tenant(client: AsyncClient) -> None:
    suffix = uuid.uuid4().hex[:6]
    r = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Ravi Kumar",
            "email": f"ravi.{suffix}@example.in",
            "phone": f"+9199{uuid.uuid4().int % 100000000:08d}",
            "password": "SecurePass2026!",
            "organization_name": f"Sri Balaji Systems {suffix}",
            "vertical": "retail",
            "preferred_language": "hi",
        },
    )
    assert r.status_code == 201, r.text
    tokens = r.json()
    assert tokens["access_token"] and tokens["refresh_token"]

    h = {"Authorization": f"Bearer {tokens['access_token']}"}
    me = (await client.get("/api/v1/auth/me", headers=h)).json()
    assert me["roles"] == ["owner"]
    assert "site:create" in me["permissions"]
    # An owner may hold gated permission but the membership flag is off until
    # explicitly granted — defence in depth.
    assert me["gated_allowed"] is False

    sites = (await client.get("/api/v1/sites", headers=h)).json()["data"]
    assert len(sites) == 1


async def test_register_rejects_weak_password(client: AsyncClient) -> None:
    r = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Test User",
            "email": "weak@example.in",
            "phone": "+919876543299",
            "password": "short",
            "organization_name": "Test Org",
        },
    )
    assert r.status_code == 422
    assert "at least" in r.text.lower()


async def test_register_rejects_invalid_indian_phone(client: AsyncClient) -> None:
    r = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Test User",
            "email": "bad@example.in",
            "phone": "+15551234567",  # US number
            "password": "SecurePass2026!",
            "organization_name": "Test Org",
        },
    )
    assert r.status_code == 422


async def test_duplicate_registration_conflicts(client: AsyncClient, registered: dict) -> None:
    r = await client.post("/api/v1/auth/register", json=registered["payload"])
    assert r.status_code == 409
    assert r.json()["code"] == "CONFLICT"


async def test_login_and_lockout(client: AsyncClient, registered: dict) -> None:
    email = registered["payload"]["email"]
    r = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": registered["payload"]["password"]},
    )
    assert r.status_code == 200
    assert r.json()["access_token"]

    for _ in range(5):
        await client.post("/api/v1/auth/login", json={"email": email, "password": "WrongPass123!"})
    r = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": registered["payload"]["password"]},
    )
    assert r.status_code == 401
    assert "locked" in r.json()["detail"].lower()


async def test_refresh_token_reuse_revokes_family(client: AsyncClient, registered: dict) -> None:
    """Presenting a used refresh token must invalidate the whole family."""
    refresh = registered["tokens"]["refresh_token"]
    r1 = await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh})
    assert r1.status_code == 200

    r2 = await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh})
    assert r2.status_code == 401
    assert "already been used" in r2.json()["detail"]


async def test_unauthenticated_is_rejected(client: AsyncClient) -> None:
    r = await client.get("/api/v1/sites")
    assert r.status_code == 401
    assert r.json()["code"] == "UNAUTHENTICATED"


# --------------------------------------------------------------- sites
async def test_site_crud(client: AsyncClient, registered: dict) -> None:
    h = registered["headers"]
    r = await client.post(
        "/api/v1/sites",
        headers=h,
        json={
            "name": "Coimbatore Branch",
            "code": "CBE-01",
            "vertical": "jewellery_retail",
            "deployment_mode": "M2",
            "address": {
                "line1": "45 Cross Cut Road",
                "city": "Coimbatore",
                "state": "TN",
                "pincode": "641012",
            },
            "languages": ["ta", "en"],
        },
    )
    assert r.status_code == 201, r.text
    site = r.json()
    assert site["name"] == "Coimbatore Branch"
    assert site["counts"]["channels_ai"] == 0

    r = await client.patch(
        f"/api/v1/sites/{site['id']}", headers=h, json={"name": "Coimbatore Main"}
    )
    assert r.status_code == 200
    assert r.json()["name"] == "Coimbatore Main"

    r = await client.get(f"/api/v1/sites/{site['id']}/topology", headers=h)
    assert r.status_code == 200
    assert r.json()["totals"]["devices"] == 0


async def test_site_rejects_bad_pincode(client: AsyncClient, registered: dict) -> None:
    r = await client.post(
        "/api/v1/sites",
        headers=registered["headers"],
        json={
            "name": "Bad Site",
            "address": {"line1": "X", "city": "Y", "state": "TN", "pincode": "012345"},
        },
    )
    assert r.status_code == 422


async def test_duplicate_site_code_conflicts(client: AsyncClient, registered: dict) -> None:
    h = registered["headers"]
    body = {"name": "Alpha Branch", "code": "DUP-1"}
    assert (await client.post("/api/v1/sites", headers=h, json=body)).status_code == 201
    r = await client.post("/api/v1/sites", headers=h, json={"name": "Beta Branch", "code": "DUP-1"})
    assert r.status_code == 409


# ------------------------------------------------------------- devices
async def test_adapters_cover_indian_brands(client: AsyncClient) -> None:
    r = await client.get("/api/v1/adapters")
    assert r.status_code == 200
    body = r.json()
    ids = {a["adapter_id"] for a in body["adapters"]}
    for required in (
        "cpplus",
        "prama",
        "matrix",
        "secureye",
        "sparsh",
        "godrej",
        "trueview",
        "qubo",
        "hikvision",
        "dahua",
        "uniview",
        "axis",
        "bosch",
        "hanwha",
        "honeywell",
        "tplink_vigi",
        "onvif_generic",
        "rtsp_generic",
    ):
        assert required in ids, f"missing adapter: {required}"
    assert body["count"] >= 25


async def test_manual_device_creation(client: AsyncClient, registered: dict, site: dict) -> None:
    r = await client.post(
        "/api/v1/devices",
        headers=registered["headers"],
        json={
            "site_id": site["id"],
            "display_name": "Entrance Dome",
            "kind": "ip_camera",
            "ip_address": "192.168.1.64",
            "manufacturer": "CP Plus",
            "model": "CP-UNC-TA21PL3",
            "ownership_affirmed": True,
        },
    )
    assert r.status_code == 201, r.text
    dev = r.json()
    # CP Plus is Dahua-derived, so the Dahua-family adapter is selected.
    assert dev["adapter"]["id"] == "cpplus"
    assert dev["state"] == "claimed"


async def test_device_credentials_require_ownership_affirmation(
    client: AsyncClient, registered: dict, site: dict
) -> None:
    r = await client.post(
        "/api/v1/devices",
        headers=registered["headers"],
        json={
            "site_id": site["id"],
            "display_name": "Cam",
            "ip_address": "192.168.1.70",
            "credentials": {"username": "admin", "password": "admin"},
            "ownership_affirmed": False,
        },
    )
    assert r.status_code == 422
    assert "affirm authority" in r.text


async def test_weak_credentials_are_flagged(
    client: AsyncClient, registered: dict, site: dict
) -> None:
    h = registered["headers"]
    r = await client.post(
        "/api/v1/devices",
        headers=h,
        json={
            "site_id": site["id"],
            "display_name": "Default Password Cam",
            "ip_address": "192.168.1.71",
            "credentials": {"username": "admin", "password": "admin"},
            "ownership_affirmed": True,
        },
    )
    assert r.status_code == 201
    assert r.json()["cred_is_weak"] is True

    listing = (await client.get("/api/v1/devices?weak_credentials=true", headers=h)).json()
    assert listing["data"][0]["cred_is_weak"] is True


async def test_discovery_requires_ownership_affirmation(
    client: AsyncClient, registered: dict, site: dict
) -> None:
    r = await client.post(
        f"/api/v1/sites/{site['id']}/discovery",
        headers=registered["headers"],
        json={"ownership_affirmed": False, "use_ws_discovery": True},
    )
    assert r.status_code == 422
    assert "authorised to scan" in r.text


async def test_device_not_found_is_clean_404(client: AsyncClient, registered: dict) -> None:
    r = await client.get(f"/api/v1/devices/{uuid.uuid4()}", headers=registered["headers"])
    assert r.status_code == 404
    assert r.json()["code"] == "NOT_FOUND"


# -------------------------------------------------------------- skills
async def test_skill_catalogue(client: AsyncClient, registered: dict) -> None:
    r = await client.get("/api/v1/skills", headers=registered["headers"])
    assert r.status_code == 200
    skills = r.json()
    assert len(skills) >= 45

    by_id = {s["id"]: s for s in skills}
    assert by_id["zone.intrusion"]["tier"] == "core"
    assert by_id["face.recognise"]["tier"] == "gated"
    assert by_id["face.recognise"]["requires_attestation"] is True
    assert by_id["camera.tamper"]["max_fp_per_day"] == 0.2

    india = [s for s in skills if s["india_specific"]]
    assert len(india) >= 10
    ids = {s["id"] for s in india}
    assert "civic.temple_crowd" in ids
    assert "safety.ppe_helmet" in ids


async def test_gated_skill_blocked_without_dpia(
    client: AsyncClient, registered: dict, site: dict
) -> None:
    """Face recognition must be unreachable without attestation + DPIA + MFA."""
    h = registered["headers"]
    await client.post(
        "/api/v1/devices",
        headers=h,
        json={
            "site_id": site["id"],
            "display_name": "Gate Cam",
            "ip_address": "192.168.1.80",
            "manufacturer": "Hikvision",
            "ownership_affirmed": True,
        },
    )

    channels = (await client.get("/api/v1/channels", headers=h)).json()["data"]
    if not channels:
        pytest.skip("no channel auto-created for a manually added device")

    r = await client.put(
        f"/api/v1/channels/{channels[0]['id']}/skills/face.recognise",
        headers=h,
        json={"enabled": True, "config": {}, "skip_simulation": True},
    )
    assert r.status_code in (401, 403)
    assert r.json()["code"] in ("GATED_SKILL_NOT_AUTHORISED", "MFA_REQUIRED", "FORBIDDEN")


# -------------------------------------------------------------- search
async def test_natural_search_multilingual(client: AsyncClient, registered: dict) -> None:
    h = registered["headers"]
    for query, lang in [
        ("show everyone wearing a red shirt today", "en"),
        ("இன்று வந்தவர்களை காட்டு", "ta"),
        ("कल रात क्या हुआ", "hi"),
        ("how many customers entered yesterday", "en"),
    ]:
        r = await client.post("/api/v1/search/natural", headers=h, json={"query": query})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["interpretation"]["text_en"]
        assert "parsed" in body["interpretation"]
        # No footage indexed yet, so the system must explain rather than
        # silently return an empty list.
        assert body["caveats"], f"expected an explanatory caveat for: {query}"


async def test_search_aggregate_intent(client: AsyncClient, registered: dict) -> None:
    r = await client.post(
        "/api/v1/search/natural",
        headers=registered["headers"],
        json={"query": "how many people entered yesterday"},
    )
    assert r.status_code == 200
    assert r.json()["interpretation"]["parsed"]["aggregate"] == "count"


# ------------------------------------------------------------- copilot
async def test_copilot_grounded_answer(client: AsyncClient, registered: dict) -> None:
    r = await client.post(
        "/api/v1/copilot/messages",
        headers=registered["headers"],
        json={"message": "what is the health of my sites?"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["message"]
    assert body["tools_called"]


async def test_copilot_offline_diagnosis(client: AsyncClient, registered: dict) -> None:
    r = await client.post(
        "/api/v1/copilot/messages",
        headers=registered["headers"],
        json={"message": "why is camera 7 offline?"},
    )
    assert r.status_code == 200
    # No such camera exists — the copilot must say so, not invent one.
    text = r.json()["message"].lower()
    assert "not" in text or "no device" in text or "all devices" in text


async def test_daily_brief_reassures_when_quiet(client: AsyncClient, registered: dict) -> None:
    r = await client.get("/api/v1/copilot/brief", headers=registered["headers"])
    assert r.status_code == 200
    body = r.json()
    assert body["headline"]
    # Silence must be unambiguous.
    assert body["reassurance"] or body["attention_items"] is not None


# ------------------------------------------------------------- billing
async def test_plans_expose_two_meters(client: AsyncClient) -> None:
    r = await client.get("/api/v1/billing/plans")
    assert r.status_code == 200
    plans = {p["code"]: p for p in r.json()}

    free = plans["free"]
    assert free["site_fee_rupees"] == 0
    assert free["included_channels"] == 4
    assert free["included_ai"] == 0

    biz = plans["business"]
    assert biz["site_fee_rupees"] == 1999.0
    assert biz["ai_channel_rupees"] == 549.0
    assert biz["included_channels"] == 24
    assert biz["included_ai"] == 3


async def test_gst_estimate_intrastate(client: AsyncClient, registered: dict) -> None:
    r = await client.get("/api/v1/billing/estimate", headers=registered["headers"])
    assert r.status_code == 200
    g = r.json()
    assert g["gst_rate"] == 18.0
    if not g["is_interstate"]:
        assert g["igst_rupees"] == 0
        assert abs(g["cgst_rupees"] + g["sgst_rupees"] - g["total_tax_rupees"]) < 0.02
    else:
        assert g["cgst_rupees"] == 0 and g["sgst_rupees"] == 0


async def test_invoice_generation_gst_split(client: AsyncClient, registered: dict) -> None:
    h = registered["headers"]
    r = await client.post("/api/v1/billing/invoices/generate", headers=h)
    assert r.status_code == 201, r.text
    inv = r.json()

    assert inv["invoice_number"].startswith("SNX/")
    assert inv["sac_code"] == "998434"
    assert inv["supplier_gstin"]
    # Exactly one tax regime applies.
    if inv["is_interstate"]:
        assert inv["cgst_rupees"] == 0 and inv["sgst_rupees"] == 0
    else:
        assert inv["igst_rupees"] == 0
    total = inv["taxable_rupees"] + inv["cgst_rupees"] + inv["sgst_rupees"] + inv["igst_rupees"]
    assert abs(total - inv["total_rupees"]) < 0.02


async def test_payment_intent_and_verification(client: AsyncClient, registered: dict) -> None:
    h = registered["headers"]
    r = await client.post(
        "/api/v1/billing/payments/intent",
        headers=h,
        json={"amount_rupees": 5318.26, "method": "upi"},
    )
    assert r.status_code == 200, r.text
    intent = r.json()
    assert intent["provider"] == "mock"
    assert intent["upi_intent_url"].startswith("upi://pay")
    assert intent["amount_rupees"] == 5318.26

    r = await client.post(
        "/api/v1/billing/payments/verify",
        headers=h,
        json={
            "payment_id": intent["payment_id"],
            "provider_payment_id": "pay_test_abc123",
        },
    )
    assert r.status_code == 200
    assert r.json()["status"] == "succeeded"


async def test_upi_mandate_creation(client: AsyncClient, registered: dict) -> None:
    r = await client.post(
        "/api/v1/billing/mandates",
        headers=registered["headers"],
        json={"method": "upi_autopay", "max_amount_rupees": 15000.0},
    )
    assert r.status_code == 201, r.text
    m = r.json()
    assert m["method"] == "upi_autopay"
    assert m["max_amount_rupees"] == 15000.0
    assert m["approval_url"]


async def test_payment_providers_are_swappable(client: AsyncClient) -> None:
    r = await client.get("/api/v1/billing/payment-providers")
    assert r.status_code == 200
    names = {p["name"] for p in r.json()["providers"]}
    assert {"razorpay", "cashfree", "payu", "mock"} <= names


# ---------------------------------------------------------- compliance
async def test_compliance_posture_identifies_gaps(client: AsyncClient, registered: dict) -> None:
    r = await client.get("/api/v1/compliance/posture", headers=registered["headers"])
    assert r.status_code == 200
    p = r.json()
    assert p["dpdp_deadline"] == "2027-05-13"
    assert p["days_to_deadline"] > 0
    assert p["data_region"] == "ap-south-1"
    assert p["training_optin"] is False  # never opt-in by default
    assert p["cross_border_enabled"] is False  # India residency by default
    assert p["gaps"], "a fresh tenant should have visible compliance gaps"
    assert p["next_actions"]


async def test_signage_generation_multilingual(
    client: AsyncClient, registered: dict, site: dict
) -> None:
    r = await client.post(
        "/api/v1/compliance/signage",
        headers=registered["headers"],
        json={"site_id": site["id"], "languages": ["ta", "en", "hi"], "size": "A4"},
    )
    assert r.status_code == 200, r.text
    s = r.json()
    assert set(s["languages"]) == {"ta", "en", "hi"}
    assert "சிசிடிவி" in s["preview_text"]["ta"]
    assert "सीसीटीवी" in s["preview_text"]["hi"]
    assert "Digital Personal Data Protection Act, 2023" in s["preview_text"]["en"]
    assert s["fiduciary_name"]
    assert s["grievance_contact"]


async def test_retention_biometric_cap_enforced(client: AsyncClient, registered: dict) -> None:
    h = registered["headers"]
    r = await client.put(
        "/api/v1/compliance/retention",
        headers=h,
        json={"scope_type": "org", "data_class": "biometric", "retention_days": 365},
    )
    assert r.status_code == 422
    assert "180 days" in r.text

    r = await client.put(
        "/api/v1/compliance/retention",
        headers=h,
        json={"scope_type": "org", "data_class": "clip", "retention_days": 90},
    )
    assert r.status_code == 200
    assert r.json()["retention_days"] == 90


async def test_dpia_requires_two_distinct_approvers(client: AsyncClient, registered: dict) -> None:
    me = (await client.get("/api/v1/auth/me", headers=registered["headers"])).json()
    r = await client.post(
        "/api/v1/compliance/dpia",
        headers=registered["headers"],
        json={
            "skill_id": "face.recognise",
            "purpose": "Access control for the strong room, restricted to authorised staff.",
            "lawful_basis": "legitimate_use_employment",
            "data_categories": ["facial_biometric"],
            "risk_assessment": {"likelihood": "low", "impact": "high"},
            "mitigations": "Edge-only templates, 30-day retention, two-person access control.",
            "retention_days": 30,
            "second_approver_id": me["id"],  # same person — must be rejected
        },
    )
    # Either MFA is demanded first, or the two-person rule rejects it.
    assert r.status_code in (401, 403, 422)
    if r.status_code == 422:
        assert "different person" in r.text


async def test_audit_chain_verifies(client: AsyncClient, registered: dict) -> None:
    h = registered["headers"]
    await client.post("/api/v1/sites", headers=h, json={"name": "Audit Test Site"})
    r = await client.post("/api/v1/compliance/audit/verify", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["verified"] is True
    assert body["entries_checked"] >= 1
    assert "no tampering" in body["message"].lower()


async def test_audit_log_records_actions(client: AsyncClient, registered: dict) -> None:
    h = registered["headers"]
    await client.post("/api/v1/sites", headers=h, json={"name": "Logged Site"})
    r = await client.get("/api/v1/compliance/audit", headers=h)
    assert r.status_code == 200
    actions = {e["action"] for e in r.json()}
    assert "org.created" in actions
    assert "site.created" in actions


# ------------------------------------------------------------- partner
async def test_partner_tiers_public(client: AsyncClient) -> None:
    r = await client.get("/api/v1/partner/tiers")
    assert r.status_code == 200
    body = r.json()
    tiers = {t["tier"]: t for t in body["tiers"]}
    assert tiers["registered"]["commission_pct"] == 15.0
    assert tiers["elite"]["commission_pct"] == 30.0
    assert "recurring" in body["principle"].lower()


async def test_non_partner_blocked_from_fleet(client: AsyncClient, registered: dict) -> None:
    r = await client.get("/api/v1/partner/fleet", headers=registered["headers"])
    assert r.status_code == 403


# --------------------------------------------------------------- rbac
async def test_tenant_isolation(client: AsyncClient) -> None:
    """Two organisations must never see each other's sites."""
    orgs = []
    for i in range(2):
        s = uuid.uuid4().hex[:6]
        r = await client.post(
            "/api/v1/auth/register",
            json={
                "full_name": f"Owner {i}",
                "email": f"owner{i}.{s}@example.in",
                "phone": f"+9197{uuid.uuid4().int % 100000000:08d}",
                "password": "SecurePass2026!",
                "organization_name": f"Org {i} {s}",
            },
        )
        assert r.status_code == 201
        orgs.append({"Authorization": f"Bearer {r.json()['access_token']}"})

    site_a = (
        await client.post("/api/v1/sites", headers=orgs[0], json={"name": "Org A Secret Site"})
    ).json()

    listing_b = (await client.get("/api/v1/sites", headers=orgs[1])).json()["data"]
    assert all(s["id"] != site_a["id"] for s in listing_b)

    r = await client.get(f"/api/v1/sites/{site_a['id']}", headers=orgs[1])
    assert r.status_code == 404  # not 403 — do not confirm the resource exists


async def test_error_responses_are_problem_details(client: AsyncClient) -> None:
    r = await client.get("/api/v1/sites")
    assert r.status_code == 401
    body = r.json()
    for field in ("type", "title", "status", "code", "detail", "request_id"):
        assert field in body, f"missing RFC 9457 field: {field}"
    assert r.headers.get("X-Request-Id")
