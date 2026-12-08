"""
Phase 3 Truthfulness & Approval Validation Tests:
- Non-default workspace_id HMAC signing and verification succeeds end-to-end across GitHub, Productivity, and Postgres MCP servers.
- Approval creation rejects ungrounded GitHub write requests missing owner/repo.
- Cross-workspace token mismatch still fails HMAC verification.
"""

import pytest
import app.core.db as db_module
from app.core.config import settings
from app.core.security import generate_approval_token
from app.models.models import User, Workspace, WorkspaceMember, AgentConversation, AgentExecution
from app.approvals.approval_service import approval_service
from mcp_servers.github_server.server import verify_approval_token as gh_verify
from mcp_servers.productivity_server.server import verify_approval_token as prod_verify


@pytest.fixture(autouse=True)
def _restore_test_db():
    yield
    db_module.configure_db_engine(settings.DATABASE_URL)


async def _seed_workspace_and_admin(tmp_path, ws_id: str):
    db_file = tmp_path / "phase3_approvals.db"
    db_module.configure_db_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    await db_module.init_system_db()

    async with db_module.AsyncSessionLocal() as db:
        user = User(
            id="usr-p3-admin",
            email="admin-p3@example.com",
            hashed_password="x",
            full_name="Phase3 Admin",
            role="admin",
            is_active=True,
        )
        ws = Workspace(id=ws_id, name="Company 99", slug=f"slug-{ws_id}")
        member = WorkspaceMember(workspace_id=ws_id, user_id="usr-p3-admin", role="admin")
        conv = AgentConversation(id="conv-p3-1", workspace_id=ws_id, user_id="usr-p3-admin", title="P3")
        exe = AgentExecution(
            id="exec-p3-1",
            conversation_id="conv-p3-1",
            user_id="usr-p3-admin",
            workspace_id=ws_id,
            user_request="execute approved write",
            status="running",
        )
        db.add_all([user, ws, member, conv, exe])
        await db.commit()


@pytest.mark.asyncio
async def test_non_default_workspace_approval_succeeds_across_all_mcp_servers(tmp_path, monkeypatch):
    ws_id = "ws-company-99"
    await _seed_workspace_and_admin(tmp_path, ws_id)

    # Ensure GitHub token env var doesn't trigger live network calls for enterprise-ops sandbox
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    async with db_module.AsyncSessionLocal() as db:
        # 1. GitHub create_issue
        gh_appr = await approval_service.create_approval_request(
            db=db,
            execution_id="exec-p3-1",
            user_id="usr-p3-admin",
            workspace_id=ws_id,
            target_system="github",
            tool_name="create_issue",
            arguments={
                "owner": "enterprise-ops",
                "repo": "auth-service",
                "title": "Test Phase 3 Issue",
                "body": "Verified workspace_id HMAC propagation",
                "labels": ["ops"],
            },
            action_summary="Create issue in enterprise-ops/auth-service",
        )
        gh_res = await approval_service.approve_and_execute(
            db=db, approval_id=gh_appr.id, approver_user_id="usr-p3-admin"
        )
        assert gh_res["status"] == "SUCCESS", f"GitHub approval failed: {gh_res}"

        # 2. Productivity create_calendar_event
        cal_appr = await approval_service.create_approval_request(
            db=db,
            execution_id="exec-p3-1",
            user_id="usr-p3-admin",
            workspace_id=ws_id,
            target_system="calendar",
            tool_name="create_calendar_event",
            arguments={
                "title": "Phase 3 Ops Sync",
                "start_time": "2026-12-08T10:00:00Z",
                "end_time": "2026-12-08T10:30:00Z",
                "attendees": ["ops@example.com"],
                "description": "Review Phase 3",
                "calendar_id": "primary",
            },
            action_summary="Schedule Phase 3 Ops Sync",
        )
        cal_res = await approval_service.approve_and_execute(
            db=db, approval_id=cal_appr.id, approver_user_id="usr-p3-admin"
        )
        assert cal_res["status"] == "SUCCESS", f"Calendar approval failed: {cal_res}"

        # 3. Postgres create_operational_task
        pg_appr = await approval_service.create_approval_request(
            db=db,
            execution_id="exec-p3-1",
            user_id="usr-p3-admin",
            workspace_id=ws_id,
            target_system="postgresql",
            tool_name="create_operational_task",
            arguments={
                "title": "Verify DB Task",
                "description": "Phase 3 workspace_id check",
                "priority": "p1",
                "incident_id": None,
                "assignee": None,
            },
            action_summary="Create operational task",
        )
        pg_res = await approval_service.approve_and_execute(
            db=db, approval_id=pg_appr.id, approver_user_id="usr-p3-admin"
        )
        assert pg_res["status"] == "SUCCESS", f"Postgres approval failed: {pg_res}"


@pytest.mark.asyncio
async def test_create_approval_request_rejects_missing_github_repo(tmp_path):
    await _seed_workspace_and_admin(tmp_path, "ws-p3-val")
    async with db_module.AsyncSessionLocal() as db:
        with pytest.raises(ValueError, match="owner.*repo"):
            await approval_service.create_approval_request(
                db=db,
                execution_id="exec-p3-1",
                user_id="usr-p3-admin",
                workspace_id="ws-p3-val",
                target_system="github",
                tool_name="create_issue",
                arguments={"owner": "", "repo": "", "title": "Missing target"},
                action_summary="Invalid issue",
            )


def test_cross_workspace_token_mismatch_rejected():
    args = {"owner": "enterprise-ops", "repo": "auth-service", "title": "T", "body": "B", "labels": []}
    token = generate_approval_token("create_issue", args, workspace_id="ws-alpha")
    assert gh_verify("create_issue", args, token, workspace_id="ws-alpha") is True
    assert gh_verify("create_issue", args, token, workspace_id="ws-beta") is False

    cal_args = {"title": "Sync", "start_time": "2026-12-08T10:00:00Z", "end_time": "2026-12-08T10:30:00Z"}
    cal_token = generate_approval_token("create_calendar_event", cal_args, workspace_id="ws-alpha")
    assert prod_verify("create_calendar_event", cal_args, cal_token, workspace_id="ws-alpha") is True
    assert prod_verify("create_calendar_event", cal_args, cal_token, workspace_id="ws-beta") is False

