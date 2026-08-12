"""API v1 router aggregation."""

from fastapi import APIRouter

from app.api.v1.endpoints import (
    ai,
    auth,
    billing,
    compliance,
    devices,
    edge,
    media,
    notifications,
    partner,
    sites,
)

api_router = APIRouter()

api_router.include_router(auth.router, prefix="/auth", tags=["Authentication"])
api_router.include_router(sites.router, tags=["Organisation & Sites"])
api_router.include_router(devices.router, tags=["Devices & Discovery"])
api_router.include_router(edge.router, tags=["Edge Nodes"])
api_router.include_router(media.router, prefix="/media", tags=["Media & Streaming"])
api_router.include_router(ai.router, tags=["AI, Skills & Search"])
api_router.include_router(notifications.router, tags=["Notifications"])
api_router.include_router(billing.router, prefix="/billing", tags=["Billing & Payments"])
api_router.include_router(compliance.router, prefix="/compliance", tags=["DPDP Compliance"])
api_router.include_router(partner.router, prefix="/partner", tags=["Partner Portal"])
