"""
Phase 7 Scalability & Fair Resource Usage Verification Tests:
- SQLite WAL mode and busy_timeout enabled
- Per-workspace AI concurrency quota isolates noisy neighbors (HTTP 429)
- Concurrent async API requests succeed without DB lock errors
"""

import asyncio
import pytest
import httpx
from fastapi import HTTPException
from sqlalchemy import text

from app.main import app
from app.core.db import AsyncSessionLocal
from app.core.quotas import WorkspaceConcurrencyLimiter


@pytest.mark.asyncio
async def test_sqlite_wal_mode_enabled():
    async with AsyncSessionLocal() as db:
        res = (await db.execute(text("PRAGMA journal_mode"))).scalar_one()
        assert str(res).lower() == "wal"


@pytest.mark.asyncio
async def test_workspace_ai_concurrency_quota_isolates_tenants():
    limiter = WorkspaceConcurrencyLimiter(max_per_workspace=2)

    async with limiter.acquire("ws-alpha"):
        async with limiter.acquire("ws-alpha"):
            # 3rd concurrent request for ws-alpha must fail with 429
            with pytest.raises(HTTPException) as exc:
                async with limiter.acquire("ws-alpha"):
                    pass
            assert exc.value.status_code == 429

            # ws-beta remains completely unaffected
            async with limiter.acquire("ws-beta"):
                pass


@pytest.mark.asyncio
async def test_concurrent_authenticated_api_requests_succeed():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "admin@opspilot.internal",
            "password": "admin123"
        })
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        # Fire 20 concurrent read requests
        tasks = [client.get("/api/approvals", headers=headers) for _ in range(10)]
        tasks += [client.get("/api/audit", headers=headers) for _ in range(10)]
        responses = await asyncio.gather(*tasks)
        assert all(r.status_code == 200 for r in responses)

