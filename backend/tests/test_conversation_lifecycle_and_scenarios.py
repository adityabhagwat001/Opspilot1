"""
Conversation Lifecycle, Cross-Tenant Isolation, & AI Scenario Tests
Covers:
- Explicit conversation creation & empty history retrieval
- Lazy conversation creation on first message & multi-turn persistence
- Cross-company and cross-role (operator vs admin) conversation isolation
- Removed workspace member blocked from resuming old conversations
- Original failing GitHub repo+issue query & all 5 predefined scenario buttons
- Human Approval Center preserved for write scenarios (Create Issue, Schedule Meeting)
"""

import uuid
import pytest
import httpx

from app.main import app


async def _register_and_login_company(client: httpx.AsyncClient, name_prefix: str):
    suffix = uuid.uuid4().hex[:8]
    email = f"admin-{name_prefix}-{suffix}@corp-{suffix}.internal"
    reg = await client.post("/api/auth/register/company", json={
        "company_name": f"{name_prefix}-{suffix}",
        "admin_full_name": f"{name_prefix} Admin",
        "admin_email": email,
        "password": "StrongPassword123!",
        "confirm_password": "StrongPassword123!",
    })
    assert reg.status_code == 200
    v_tok = reg.json()["verification_token"]
    ws_id = reg.json()["workspace_id"]
    await client.post("/api/auth/verify-email", json={"token": v_tok})
    login = await client.post("/api/auth/login", json={
        "email": email,
        "password": "StrongPassword123!",
    })
    assert login.status_code == 200
    tok = login.json()["access_token"]
    ver = await client.post(
        "/api/company/verification/manual-verify",
        json={"justification": "test setup"},
        headers={"Authorization": f"Bearer {tok}", "X-Workspace-Id": ws_id},
    )
    assert ver.status_code == 200
    return tok, ws_id


@pytest.mark.asyncio
async def test_conversation_lifecycle_and_multi_turn_persistence():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        token, _ = await _register_and_login_company(client, "ConvLife")
        headers = {"Authorization": f"Bearer {token}"}

        # 1. Explicit New Chat creation returns valid ID and empty history
        created = await client.post("/api/chat/conversations", json={"title": "Ops Triage"}, headers=headers)
        assert created.status_code == 200
        conv_id = created.json()["id"]

        hist0 = await client.get(f"/api/chat/conversations/{conv_id}/messages", headers=headers)
        assert hist0.status_code == 200
        assert hist0.json() == []

        # 2. First message & multi-turn continuation
        m1 = await client.post("/api/chat/message", json={
            "conversation_id": conv_id,
            "message": "Check active operational incidents in PostgreSQL.",
        }, headers=headers)
        assert m1.status_code == 200
        assert m1.json()["conversation_id"] == conv_id

        m2 = await client.post("/api/chat/message", json={
            "conversation_id": conv_id,
            "message": "Check my unread emails.",
        }, headers=headers)
        assert m2.status_code == 200
        assert m2.json()["conversation_id"] == conv_id

        # 3. History persists (2 user + 2 assistant = 4 messages)
        hist = await client.get(f"/api/chat/conversations/{conv_id}/messages", headers=headers)
        assert hist.status_code == 200
        assert len(hist.json()) == 4

        # 4. Lazy creation (no conversation_id supplied) also works cleanly
        lazy = await client.post("/api/chat/message", json={
            "message": "check my all repos and if it have any issue then show me",
        }, headers=headers)
        assert lazy.status_code == 200
        lazy_data = lazy.json()
        assert lazy_data["conversation_id"] != conv_id
        planned_tools = [a["tool"] for a in lazy_data.get("planned_actions", [])]
        assert "list_repositories" in planned_tools
        assert "list_issues" in planned_tools


@pytest.mark.asyncio
async def test_cross_company_and_operator_conversation_isolation_and_removal():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        tok_a, ws_a = await _register_and_login_company(client, "Alpha")
        tok_b, ws_b = await _register_and_login_company(client, "Beta")
        h_a = {"Authorization": f"Bearer {tok_a}"}
        h_b = {"Authorization": f"Bearer {tok_b}"}

        # Company A creates a private conversation
        conv_a = (await client.post("/api/chat/conversations", json={"title": "Alpha Secret"}, headers=h_a)).json()["id"]

        # Company B cannot read, send, rename, or delete Company A's conversation
        assert (await client.get(f"/api/chat/conversations/{conv_a}/messages", headers=h_b)).status_code == 404
        assert (await client.post("/api/chat/message", json={"conversation_id": conv_a, "message": "hi"}, headers=h_b)).status_code == 404
        assert (await client.patch(f"/api/chat/conversations/{conv_a}", json={"title": "hacked"}, headers=h_b)).status_code == 404
        assert (await client.delete(f"/api/chat/conversations/{conv_a}", headers=h_b)).status_code == 404

        # Invite an operator in Company A (using Company A's verified domain)
        me_a = (await client.get("/api/company", headers=h_a)).json()
        dom_a = me_a.get("official_domain") or "alpha.internal"
        emp_email = f"op-{uuid.uuid4().hex[:8]}@{dom_a}"
        inv = await client.post("/api/auth/invite", json={"email": emp_email, "role": "operator"}, headers=h_a)
        assert inv.status_code == 200
        await client.post("/api/auth/register-invite", json={
            "token": inv.json()["invitation_token"],
            "full_name": "Alpha Operator",
            "password": "OperatorPassword123!",
            "confirm_password": "OperatorPassword123!",
        })
        op_login = await client.post("/api/auth/login", json={"email": emp_email, "password": "OperatorPassword123!"})
        h_op = {"Authorization": f"Bearer {op_login.json()['access_token']}"}

        # Operator in Company A CANNOT access Admin's private conversation
        assert (await client.get(f"/api/chat/conversations/{conv_a}/messages", headers=h_op)).status_code == 404
        assert (await client.post("/api/chat/message", json={"conversation_id": conv_a, "message": "hi"}, headers=h_op)).status_code == 404

        # Operator creates their own conversation, then is removed from Company A
        op_conv = (await client.post("/api/chat/conversations", json={"title": "Op Chat"}, headers=h_op)).json()["id"]
        mems = (await client.get("/api/company/members", headers=h_a)).json()
        op_member_id = next(m["member_id"] for m in mems if m["email"] == emp_email)
        del_res = await client.delete(f"/api/company/members/{op_member_id}", headers=h_a)
        assert del_res.status_code == 200

        # Removed operator is immediately blocked with 403 Forbidden
        assert (await client.get(f"/api/chat/conversations/{op_conv}/messages", headers=h_op)).status_code == 403
        assert (await client.post("/api/chat/message", json={"conversation_id": op_conv, "message": "hi"}, headers=h_op)).status_code == 403


@pytest.mark.asyncio
async def test_all_five_predefined_scenarios_and_approval_gates():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        token, _ = await _register_and_login_company(client, "Scenarios")
        headers = {"Authorization": f"Bearer {token}"}

        scenarios = [
            ("List all active operational incidents in PostgreSQL and summarize their severity.", False, "list_incidents"),
            ("Check the open issues in my repository and identify the highest-priority problems.", False, "list_issues"),
            ("Create a GitHub issue in opspilot-demo titled 'Investigate database latency' with details about slow queries.", True, "create_issue"),
            ("Check my unread emails and summarize any urgent infrastructure alerts or incidents.", False, "get_unread_messages"),
            ("Schedule an operational standup meeting for tomorrow at 3 PM UTC with the DevOps on-call team.", True, "create_calendar_event"),
        ]

        for prompt, expects_approval, expected_tool in scenarios:
            res = await client.post("/api/chat/message", json={"message": prompt}, headers=headers)
            assert res.status_code == 200, f"Scenario failed for: {prompt}"
            data = res.json()
            planned_tools = [a["tool"] for a in data.get("planned_actions", [])]
            assert expected_tool in planned_tools, f"Expected {expected_tool} in {planned_tools}"
            if expects_approval:
                assert data.get("status") == "awaiting_approval"
                assert data.get("pending_approval") is not None
            else:
                assert data.get("status") != "awaiting_approval"

