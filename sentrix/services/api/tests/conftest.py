"""Pytest fixtures — isolated in-memory database per test."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncGenerator

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("ENV", "local")
os.environ.setdefault("PAYMENT_PROVIDER", "mock")
os.environ.setdefault("SECRET_KEY", "test-secret-key-for-pytest-only-0123456789")

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.core.shared_state import MemoryStore, set_store
from app.main import app
from app.models import Plan
from app.services.billing import DEFAULT_PLANS
from app.services.skills import SkillService


@pytest.fixture(autouse=True)
def fresh_shared_state():
    """Give every test its own shared store.

    Discovery jobs and rate-limit windows live in the shared store; without a
    reset they would leak across tests and make rate-limit assertions depend
    on execution order.
    """
    set_store(MemoryStore())
    yield
    set_store(None)


@pytest.fixture(scope="session")
def event_loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture
async def engine():
    eng = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def session_factory(engine):
    return async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)


@pytest_asyncio.fixture
async def db(session_factory) -> AsyncGenerator[AsyncSession, None]:
    async with session_factory() as s:
        yield s
        await s.commit()


@pytest_asyncio.fixture
async def seeded(session_factory) -> None:
    """Load plans and the skill catalogue."""
    async with session_factory() as s:
        for spec in DEFAULT_PLANS:
            s.add(Plan(**spec))
        await SkillService(s).seed_catalogue()
        await s.commit()


@pytest_asyncio.fixture
async def client(session_factory, seeded) -> AsyncGenerator[AsyncClient, None]:
    async def _override() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as s:
            try:
                yield s
                await s.commit()
            except Exception:
                await s.rollback()
                raise

    app.dependency_overrides[get_db] = _override
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def registered(client: AsyncClient) -> dict:
    """A registered organisation with an owner and an auth header."""
    suffix = uuid.uuid4().hex[:6]
    payload = {
        "full_name": "Meena Krishnan",
        "email": f"meena.{suffix}@meenakshijewellers.in",
        "phone": f"+9198{uuid.uuid4().int % 100000000:08d}",
        "password": "StrongPass2026!",
        "organization_name": f"Meenakshi Jewellers {suffix}",
        "vertical": "jewellery_retail",
        "preferred_language": "ta",
    }
    r = await client.post("/api/v1/auth/register", json=payload)
    assert r.status_code == 201, r.text
    tokens = r.json()
    return {
        "tokens": tokens,
        "headers": {"Authorization": f"Bearer {tokens['access_token']}"},
        "payload": payload,
    }


@pytest_asyncio.fixture
async def site(client: AsyncClient, registered: dict) -> dict:
    r = await client.get("/api/v1/sites", headers=registered["headers"])
    assert r.status_code == 200, r.text
    sites = r.json()["data"]
    assert sites, "registration should create a default site"
    return sites[0]
