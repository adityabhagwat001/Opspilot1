"""
Tests for Secure Environment Separation, Local Dev Email Inbox,
Simulated DNS Verification (reserved demo domains only), Demo Seed Script,
and Production Enforcement.
"""

import uuid
import httpx
import pytest
from app.main import app
from app.core.config import Settings, settings
from app.services.email_service import clear_dev_inbox
from app.services.dns_verification import clear_simulated_dns_txt
from scripts.seed_demo_orgs import seed_demo_data


@pytest.mark.asyncio
async def test_full_demo_org_registration_local_inbox_and_simulated_dns():
    clear_dev_inbox()
    clear_simulated_dns_txt()
    domain = f"demo-{uuid.uuid4().hex[:6]}.example"
    admin_email = f"admin@{domain}"
    op_email = f"op@{domain}"
    viewer_email = f"viewer@{domain}"

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Dev environment endpoint reports non-production
        env_res = await client.get("/api/dev/environment")
        assert env_res.status_code == 200
        assert env_res.json()["email_provider"] == "local_inbox"
        assert env_res.json()["dns_provider"] == "simulated"

        # 2. Register demo organization
        reg = await client.post(
            "/api/auth/register/company",
            json={
                "company_name": "Demo Example Corp",
                "official_domain": domain,
                "admin_full_name": "Demo Admin",
                "admin_email": admin_email,
                "password": "DemoAdminPassword123!",
                "confirm_password": "DemoAdminPassword123!",
            },
        )
        assert reg.status_code == 200
        ws_id = reg.json()["workspace_id"]
        dns_challenge = reg.json()["dns_challenge_token"]
        assert reg.json()["is_reserved_demo_domain"] is True

        # 3. Login blocked before email verification
        pre_login = await client.post(
            "/api/auth/login",
            json={"email": admin_email, "password": "DemoAdminPassword123!"},
        )
        assert pre_login.status_code == 403

        # 4. Inspect local dev inbox for verification email
        inbox = await client.get("/api/dev/inbox", params={"email": admin_email})
        assert inbox.status_code == 200
        msgs = inbox.json()["messages"]
        assert len(msgs) >= 1
        v_token = msgs[0]["token"]
        assert v_token

        # 5. Verify admin email & ensure token cannot be reused
        v_res = await client.post("/api/auth/verify-email", json={"token": v_token})
        assert v_res.status_code == 200
        assert (await client.post("/api/auth/verify-email", json={"token": v_token})).status_code == 400

        # 6. Admin login succeeds
        login_res = await client.post(
            "/api/auth/login",
            json={"email": admin_email, "password": "DemoAdminPassword123!"},
        )
        assert login_res.status_code == 200
        headers = {"Authorization": f"Bearer {login_res.json()['access_token']}", "X-Workspace-Id": ws_id}

        # 7. Real corporate domain rejected by simulated DNS publisher
        real_dns_attempt = await client.post(
            "/api/dev/dns/publish",
            json={"domain": "tata.com", "challenge_token": dns_challenge},
        )
        assert real_dns_attempt.status_code == 400

        # 8. Invalid challenge fails verification, then valid simulated DNS publish succeeds
        assert (await client.post("/api/company/verification/dns-verify", json={}, headers=headers)).status_code == 400
        pub = await client.post(
            "/api/dev/dns/publish",
            json={"domain": domain, "challenge_token": dns_challenge},
        )
        assert pub.status_code == 200
        dns_ok = await client.post("/api/company/verification/dns-verify", json={}, headers=headers)
        assert dns_ok.status_code == 200, dns_ok.text
        assert dns_ok.json()["verification_status"] == "verified"

        # 9. Invite Operator & Viewer -> delivered to local dev inbox -> onboard & login
        for emp_email, role, name in [(op_email, "operator", "Demo Op"), (viewer_email, "viewer", "Demo Viewer")]:
            inv = await client.post(
                "/api/auth/invite",
                json={"email": emp_email, "employee_name": name, "role": role, "hr_record_confirmed": True},
                headers=headers,
            )
            assert inv.status_code == 200
            emp_inbox = await client.get("/api/dev/inbox", params={"email": emp_email})
            inv_token = emp_inbox.json()["messages"][0]["token"]

            acc = await client.post(
                "/api/auth/register-invite",
                json={
                    "token": inv_token,
                    "full_name": name,
                    "password": "EmpPassword123!",
                    "confirm_password": "EmpPassword123!",
                },
            )
            assert acc.status_code == 200

            emp_login = await client.post(
                "/api/auth/login",
                json={"email": emp_email, "password": "EmpPassword123!"},
            )
            assert emp_login.status_code == 200
            assert emp_login.json()["user"]["role"] == role


@pytest.mark.asyncio
async def test_production_blocks_dev_providers_and_dev_endpoints(monkeypatch):
    # 1. Production config validation rejects local_inbox / simulated DNS
    with pytest.raises(RuntimeError, match="EMAIL_PROVIDER"):
        Settings(
            ENVIRONMENT="production",
            EMAIL_PROVIDER="local_inbox",
            DNS_VERIFICATION_PROVIDER="live_dns",
            SECRET_KEY="A" * 40,
            APPROVAL_SECRET="B" * 40,
            GITHUB_WEBHOOK_SECRET="C" * 40,
            ENCRYPTION_KEY="D" * 40,
        ).validate_production_security()

    with pytest.raises(RuntimeError, match="DNS_VERIFICATION_PROVIDER"):
        Settings(
            ENVIRONMENT="production",
            EMAIL_PROVIDER="smtp",
            DNS_VERIFICATION_PROVIDER="simulated",
            SECRET_KEY="A" * 40,
            APPROVAL_SECRET="B" * 40,
            GITHUB_WEBHOOK_SECRET="C" * 40,
            ENCRYPTION_KEY="D" * 40,
        ).validate_production_security()

    # 2. Dev endpoints return 404 when ENVIRONMENT=production
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        env_res = await client.get("/api/dev/environment")
        assert env_res.status_code == 200
        assert env_res.json()["is_dev_or_demo"] is False
        assert (await client.get("/api/dev/inbox")).status_code == 404
        assert (
            await client.post("/api/dev/dns/publish", json={"domain": "acme.example", "challenge_token": "x"})
        ).status_code == 404

    # 3. Demo seed script refuses to run in production
    with pytest.raises(RuntimeError, match="REFUSED"):
        await seed_demo_data()


@pytest.mark.asyncio
async def test_demo_seed_script_idempotent_and_isolated():
    res1 = await seed_demo_data(reset=True)
    assert res1["created_orgs"] == 2
    assert res1["created_users"] == 6

    # Repeatable without duplicates
    res2 = await seed_demo_data(reset=False)
    assert res2["created_orgs"] == 0
    assert res2["created_users"] == 0

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        acme_login = await client.post(
            "/api/auth/login",
            json={"email": "admin@acme.example", "password": "DemoOpsPass123!"},
        )
        assert acme_login.status_code == 200
        acme_tok = acme_login.json()["access_token"]

        # Acme admin cannot access Nova Systems Demo workspace
        cross = await client.get(
            "/api/company/members",
            headers={"Authorization": f"Bearer {acme_tok}", "X-Workspace-Id": "ws-demo-nova"},
        )
        assert cross.status_code == 403

