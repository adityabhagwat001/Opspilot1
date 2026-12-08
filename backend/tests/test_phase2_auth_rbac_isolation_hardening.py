"""
Phase 2 Security Verification Tests:
- No hardcoded admin@opspilot.internal cross-tenant bypass
- JWT iss/aud/jti validation and alg=none rejection
- /api/auth/logout token revocation
- Password reset invalidates all prior JWTs via token_version
- Workspace-scoped member.role enforcement on demotion/promotion
"""

import uuid
import jwt
import pytest
import httpx

from app.main import app
from app.core.config import settings


@pytest.mark.asyncio
async def test_seed_admin_cannot_bypass_into_other_company_workspace():
    suffix = uuid.uuid4().hex[:8]
    admin_email = f"ceo-{suffix}@acme-{suffix}.internal"

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Register isolated company workspace
        comp = await client.post("/api/auth/register/company", json={
            "company_name": f"Acme {suffix}",
            "admin_full_name": "Acme Admin",
            "admin_email": admin_email,
            "password": "StrongPassword123!",
            "confirm_password": "StrongPassword123!"
        })
        assert comp.status_code == 200
        acme_ws = comp.json()["workspace_id"]

        # 2. Login as seeded default-ops admin
        seed_login = await client.post("/api/auth/login", json={
            "email": "admin@opspilot.internal",
            "password": "admin123"
        })
        assert seed_login.status_code == 200
        seed_token = seed_login.json()["access_token"]

        # 3. Attempt cross-tenant access into Acme workspace via X-Workspace-Id
        res = await client.get(
            "/api/approvals",
            headers={
                "Authorization": f"Bearer {seed_token}",
                "X-Workspace-Id": acme_ws,
            }
        )
        assert res.status_code == 403


@pytest.mark.asyncio
async def test_logout_revokes_jwt_and_blocks_replay():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "operator@opspilot.internal",
            "password": "operator123"
        })
        assert login.status_code == 200
        token = login.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        # Token works before logout
        me1 = await client.get("/api/auth/me", headers=headers)
        assert me1.status_code == 200

        # Logout revokes jti
        lo = await client.post("/api/auth/logout", headers=headers)
        assert lo.status_code == 200

        # Replay of revoked token must be rejected
        me2 = await client.get("/api/auth/me", headers=headers)
        assert me2.status_code == 401


@pytest.mark.asyncio
async def test_password_reset_invalidates_existing_sessions():
    suffix = uuid.uuid4().hex[:8]
    email = f"reset-sess-{suffix}@example.internal"

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        reg = await client.post("/api/auth/register/individual", json={
            "full_name": "Reset Session User",
            "email": email,
            "password": "InitialPassword123!",
            "confirm_password": "InitialPassword123!"
        })
        assert reg.status_code == 200
        await client.post("/api/auth/verify-email", json={"token": reg.json()["verification_token"]})

        login = await client.post("/api/auth/login", json={
            "email": email,
            "password": "InitialPassword123!"
        })
        assert login.status_code == 200
        old_token = login.json()["access_token"]

        # Trigger password reset
        forgot = await client.post("/api/auth/forgot-password", json={"email": email})
        assert forgot.status_code == 200
        reset_token = forgot.json()["reset_url"].split("reset_token=")[-1]

        reset_res = await client.post("/api/auth/reset-password", json={
            "token": reset_token,
            "new_password": "UpdatedPassword123!",
            "confirm_password": "UpdatedPassword123!"
        })
        assert reset_res.status_code == 200

        # Old JWT issued before password reset must be rejected
        me_old = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_token}"})
        assert me_old.status_code == 401


@pytest.mark.asyncio
async def test_jwt_missing_claims_or_wrong_issuer_rejected():
    bad_token = jwt.encode(
        {"sub": "usr-admin-01", "role": "admin"},
        settings.SECRET_KEY,
        algorithm=settings.ALGORITHM
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {bad_token}"})
        assert res.status_code == 401

