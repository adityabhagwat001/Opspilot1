"""
Phase 9 Enterprise IAM, Onboarding, MFA, Session Rotation, Offboarding & Multi-Tenant Isolation Tests.
"""

import uuid
import datetime
import httpx
import pytest
from sqlalchemy import select
from app.main import app
from app.core.db import AsyncSessionLocal
from app.core.totp import compute_totp_code
from app.models.models import (
    User,
    Workspace,
    WorkspaceMember,
    WorkspaceInvitation,
    OrganizationDomain,
    AuthSession,
    ApprovalRequest,
    AuditLog,
    AgentConversation,
    AgentExecution,
)
import app.api.company as company_api


async def _register_and_verify_org(client: httpx.AsyncClient, domain: str, org_name: str, monkeypatch=None):
    admin_email = f"admin-{uuid.uuid4().hex[:8]}@{domain}"
    res = await client.post(
        "/api/auth/register/company",
        json={
            "company_name": org_name,
            "company_email": f"ops@{domain}",
            "company_website": f"https://{domain}",
            "official_domain": domain,
            "admin_full_name": f"{org_name} Admin",
            "admin_email": admin_email,
            "password": "StrongAdminPassword123!",
            "confirm_password": "StrongAdminPassword123!",
        },
    )
    assert res.status_code == 200, res.text
    data = res.json()
    ws_id = data["workspace_id"]
    v_token = data["verification_token"]
    dns_token = data["dns_challenge_token"]
    assert data["verification_status"] == "pending"

    # Verify admin email
    ev = await client.post("/api/auth/verify-email", json={"token": v_token})
    assert ev.status_code == 200

    # Login
    login_res = await client.post(
        "/api/auth/login",
        json={"email": admin_email, "password": "StrongAdminPassword123!"},
    )
    assert login_res.status_code == 200, login_res.text
    tokens = login_res.json()
    headers = {"Authorization": f"Bearer {tokens['access_token']}", "X-Workspace-Id": ws_id}
    return ws_id, admin_email, dns_token, headers, tokens


@pytest.mark.asyncio
async def test_public_individual_registration_disabled():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post(
            "/api/auth/register/individual",
            json={
                "full_name": "Outsider",
                "email": f"outsider-{uuid.uuid4().hex[:6]}@evil.com",
                "password": "Password123!",
                "confirm_password": "Password123!",
            },
        )
        assert res.status_code == 403


@pytest.mark.asyncio
async def test_org_verification_blocks_unverified_and_prevents_duplicate_domain(monkeypatch):
    domain = f"acme-{uuid.uuid4().hex[:6]}.example"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        ws_id, _, dns_token, headers, _ = await _register_and_verify_org(client, domain, "Acme Verify Org")

        # Unverified org blocked from confidential integrations, chat execution, and inviting
        assert (await client.get("/api/integrations", headers=headers)).status_code == 403
        assert (await client.post("/api/chat/message", json={"message": "hello"}, headers=headers)).status_code == 403
        assert (
            await client.post(
                "/api/auth/invite",
                json={"email": f"emp@{domain}", "role": "operator", "hr_record_confirmed": True},
                headers=headers,
            )
        ).status_code == 403

        # DNS verification succeeds when TXT record matches challenge
        async def fake_verify_dns(dom: str, expected: str) -> bool:
            return dom == domain and expected == dns_token

        monkeypatch.setattr(company_api, "verify_dns_txt_challenge", fake_verify_dns)
        ver_res = await client.post("/api/company/verification/dns-verify", json={}, headers=headers)
        assert ver_res.status_code == 200, ver_res.text
        assert ver_res.json()["verification_status"] == "verified"

        # Now integrations are accessible
        assert (await client.get("/api/integrations", headers=headers)).status_code == 200

        # Second org attempting to claim the already-verified domain is rejected
        dup_res = await client.post(
            "/api/auth/register/company",
            json={
                "company_name": "Fake Impersonator",
                "official_domain": domain,
                "admin_full_name": "Attacker",
                "admin_email": f"attacker-{uuid.uuid4().hex[:6]}@{domain}",
                "password": "Password123!",
                "confirm_password": "Password123!",
            },
        )
        assert dup_res.status_code == 400
        assert "already verified" in dup_res.json()["detail"].lower()


@pytest.mark.asyncio
async def test_invitation_domain_check_non_consuming_validate_resend_and_replay_block(monkeypatch):
    domain = f"inv-{uuid.uuid4().hex[:6]}.example"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        ws_id, _, _, headers, _ = await _register_and_verify_org(client, domain, "Invite Org")
        assert (await client.post("/api/company/verification/manual-verify", json={"justification": "test"}, headers=headers)).status_code == 200

        # Unapproved external domain rejected
        bad_dom = await client.post(
            "/api/auth/invite",
            json={"email": "outsider@gmail.com", "role": "operator", "hr_record_confirmed": True},
            headers=headers,
        )
        assert bad_dom.status_code == 400

        # Valid employee invitation
        emp_email = f"eng1-{uuid.uuid4().hex[:6]}@{domain}"
        inv_res = await client.post(
            "/api/auth/invite",
            json={"email": emp_email, "employee_name": "Eng One", "role": "viewer", "hr_record_confirmed": True},
            headers=headers,
        )
        assert inv_res.status_code == 200, inv_res.text
        inv_id = inv_res.json()["invitation_id"]
        old_token = inv_res.json()["invitation_token"]

        # Raw token is NOT stored in DB
        async with AsyncSessionLocal() as db:
            inv_row = (await db.execute(select(WorkspaceInvitation).where(WorkspaceInvitation.id == inv_id))).scalar_one()
            assert inv_row.invitation_token != old_token
            assert inv_row.invitation_token.startswith("sha256:")
            assert inv_row.token_hash is not None

        # Duplicate pending invite rejected
        dup = await client.post(
            "/api/auth/invite",
            json={"email": emp_email, "role": "viewer", "hr_record_confirmed": True},
            headers=headers,
        )
        assert dup.status_code == 400

        # Read-only validate does NOT consume token (can be called repeatedly)
        val1 = await client.get("/api/auth/invite/validate", params={"token": old_token})
        val2 = await client.get("/api/auth/invite/validate", params={"token": old_token})
        assert val1.status_code == 200 and val2.status_code == 200
        assert val1.json()["invited_email"] == emp_email
        assert val1.json()["assigned_role"] == "viewer"

        # Resending revokes old token and issues new token
        resend_res = await client.post(f"/api/company/invitations/{inv_id}/resend", headers=headers)
        assert resend_res.status_code == 200
        new_token = resend_res.json()["invitation_token"]
        assert new_token != old_token

        old_accept = await client.post(
            "/api/auth/register-invite",
            json={"token": old_token, "full_name": "Eng One", "password": "EmpPassword123!", "confirm_password": "EmpPassword123!"},
        )
        assert old_accept.status_code == 400

        # Accept with new token succeeds
        ok_accept = await client.post(
            "/api/auth/register-invite",
            json={"token": new_token, "full_name": "Eng One", "password": "EmpPassword123!", "confirm_password": "EmpPassword123!"},
        )
        assert ok_accept.status_code == 200

        # Replay of accepted token fails
        replay = await client.post(
            "/api/auth/register-invite",
            json={"token": new_token, "full_name": "Eng One", "password": "EmpPassword123!", "confirm_password": "EmpPassword123!"},
        )
        assert replay.status_code == 400


@pytest.mark.asyncio
async def test_mfa_enrollment_challenge_and_refresh_token_reuse_detection():
    domain = f"mfa-{uuid.uuid4().hex[:6]}.example"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        ws_id, admin_email, _, headers, tokens = await _register_and_verify_org(client, domain, "MFA Org")

        # 1. Enroll MFA
        enroll = await client.post("/api/auth/mfa/enroll", headers=headers)
        assert enroll.status_code == 200
        secret = enroll.json()["secret"]
        code = compute_totp_code(secret)

        verify_setup = await client.post("/api/auth/mfa/verify-setup", json={"code": code}, headers=headers)
        assert verify_setup.status_code == 200
        recovery_codes = verify_setup.json()["recovery_codes"]
        assert len(recovery_codes) == 8

        # 2. Login now requires MFA challenge
        step1 = await client.post("/api/auth/login", json={"email": admin_email, "password": "StrongAdminPassword123!"})
        assert step1.status_code == 200
        assert step1.json()["mfa_required"] is True
        assert step1.json()["access_token"] == ""
        challenge_tok = step1.json()["mfa_challenge_token"]

        # Complete challenge with TOTP code
        step2 = await client.post(
            "/api/auth/mfa/challenge",
            json={"mfa_challenge_token": challenge_tok, "totp_code": compute_totp_code(secret)},
        )
        assert step2.status_code == 200
        r1 = step2.json()["refresh_token"]
        assert step2.json()["access_token"]

        # 3. Refresh token rotation
        rot = await client.post("/api/auth/refresh", json={"refresh_token": r1})
        assert rot.status_code == 200
        r2 = rot.json()["refresh_token"]
        assert r2 != r1

        # 4. Reusing old refresh token r1 triggers reuse detection and revokes r2 as well
        reuse = await client.post("/api/auth/refresh", json={"refresh_token": r1})
        assert reuse.status_code == 401
        assert "reuse detected" in reuse.json()["detail"].lower()

        after_reuse = await client.post("/api/auth/refresh", json={"refresh_token": r2})
        assert after_reuse.status_code == 401


@pytest.mark.asyncio
async def test_offboarding_revokes_sessions_cancels_approvals_and_isolates_tenants():
    dom_a = f"orga-{uuid.uuid4().hex[:6]}.example"
    dom_b = f"orgb-{uuid.uuid4().hex[:6]}.example"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        ws_a, _, _, headers_a, _ = await _register_and_verify_org(client, dom_a, "Org A")
        ws_b, _, _, headers_b, _ = await _register_and_verify_org(client, dom_b, "Org B")
        await client.post("/api/company/verification/manual-verify", json={"justification": "test"}, headers=headers_a)
        await client.post("/api/company/verification/manual-verify", json={"justification": "test"}, headers=headers_b)

        # Invite & onboard operator in Org A
        emp_email = f"op-{uuid.uuid4().hex[:6]}@{dom_a}"
        inv = await client.post(
            "/api/auth/invite",
            json={"email": emp_email, "employee_name": "Op A", "role": "operator", "hr_record_confirmed": True},
            headers=headers_a,
        )
        tok = inv.json()["invitation_token"]
        await client.post(
            "/api/auth/register-invite",
            json={"token": tok, "full_name": "Op A", "password": "OpPassword123!", "confirm_password": "OpPassword123!"},
        )
        op_login = await client.post("/api/auth/login", json={"email": emp_email, "password": "OpPassword123!"})
        assert op_login.status_code == 200
        op_token = op_login.json()["access_token"]
        op_refresh = op_login.json()["refresh_token"]
        op_id = op_login.json()["user"]["id"]
        op_headers_a = {"Authorization": f"Bearer {op_token}", "X-Workspace-Id": ws_a}
        op_headers_b = {"Authorization": f"Bearer {op_token}", "X-Workspace-Id": ws_b}

        # Cross-tenant isolation: Org A operator cannot access Org B
        assert (await client.get("/api/approvals", headers=op_headers_b)).status_code == 403
        assert (await client.get("/api/integrations", headers=op_headers_b)).status_code == 403

        # Seed a pending approval created by Op A in Org A
        async with AsyncSessionLocal() as db:
            conv = AgentConversation(id=f"conv-{uuid.uuid4().hex[:8]}", workspace_id=ws_a, user_id=op_id, title="T")
            exe = AgentExecution(
                id=f"exe-{uuid.uuid4().hex[:8]}",
                conversation_id=conv.id,
                user_id=op_id,
                workspace_id=ws_a,
                user_request="create issue",
                status="awaiting_approval",
            )
            appr = ApprovalRequest(
                id=f"appr-{uuid.uuid4().hex[:8]}",
                execution_id=exe.id,
                requesting_user_id=op_id,
                workspace_id=ws_a,
                target_system="github",
                tool_name="create_issue",
                canonical_action_arguments="{}",
                action_summary="Pending issue",
                action_hash="h1",
                approval_status="pending",
                expires_at=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1),
            )
            db.add_all([conv, exe, appr])
            await db.commit()
            appr_id = appr.id

        # Find Op A's member_id
        mems = (await client.get("/api/company/members", headers=headers_a)).json()
        op_mem = next(m for m in mems if m["user_id"] == op_id)
        admin_mem = next(m for m in mems if m["role"] == "admin")

        # Last-admin protection
        sole_admin_susp = await client.post(
            f"/api/company/members/{admin_mem['member_id']}/suspend",
            json={"reason": "test"},
            headers=headers_a,
        )
        assert sole_admin_susp.status_code == 400

        # Suspend Op A
        susp = await client.post(
            f"/api/company/members/{op_mem['member_id']}/suspend",
            json={"reason": "Employee left organization"},
            headers=headers_a,
        )
        assert susp.status_code == 200

        # Op A's API access, refresh token, and login are immediately blocked
        assert (await client.get("/api/approvals", headers=op_headers_a)).status_code == 403
        assert (await client.post("/api/auth/refresh", json={"refresh_token": op_refresh})).status_code in (401, 403)
        assert (await client.post("/api/auth/login", json={"email": emp_email, "password": "OpPassword123!"})).status_code == 403

        # Pending approval from deactivated employee was cancelled and audit logs preserved
        async with AsyncSessionLocal() as db:
            appr_after = (await db.execute(select(ApprovalRequest).where(ApprovalRequest.id == appr_id))).scalar_one()
            assert appr_after.approval_status == "rejected"
            audits = (await db.execute(select(AuditLog).where(AuditLog.workspace_id == ws_a, AuditLog.action_type == "MEMBER_SUSPENDED"))).scalars().all()
            assert len(audits) >= 1

        # Reactivate Op A -> access restored
        react = await client.post(f"/api/company/members/{op_mem['member_id']}/reactivate", headers=headers_a)
        assert react.status_code == 200
        assert (await client.post("/api/auth/login", json={"email": emp_email, "password": "OpPassword123!"})).status_code == 200
