"""
Phase 4 Truthfulness Tests — Real GitHub Write Execution Verification & Error Reporting:
- Missing token on non-mock repo returns UNAUTHENTICATED and marks approval FAILED (never fabricates success).
- GitHub API 401/403/404/422 errors are truthfully classified with http_status and mark approval FAILED.
- Verified 201 responses from GitHub API record SUCCEEDED with real html_url and issue/PR number.
"""

import json
import httpx
import pytest
import app.core.db as db_module
from app.core.config import settings
from app.models.models import User, Workspace, WorkspaceMember, AgentConversation, AgentExecution
from app.approvals.approval_service import approval_service
import mcp_servers.github_server.server as gh_server


@pytest.fixture(autouse=True)
def _restore_test_db():
    yield
    db_module.configure_db_engine(settings.DATABASE_URL)


async def _seed_p4_db(tmp_path, ws_id: str):
    db_file = tmp_path / "phase4_gh.db"
    db_module.configure_db_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    await db_module.init_system_db()

    async with db_module.AsyncSessionLocal() as db:
        user = User(
            id="usr-p4-admin",
            email="admin-p4@example.com",
            hashed_password="x",
            full_name="Phase4 Admin",
            role="admin",
            is_active=True,
        )
        ws = Workspace(id=ws_id, name="Real Ops Co", slug=f"slug-{ws_id}")
        member = WorkspaceMember(workspace_id=ws_id, user_id="usr-p4-admin", role="admin")
        conv = AgentConversation(id="conv-p4-1", workspace_id=ws_id, user_id="usr-p4-admin", title="P4")
        exe = AgentExecution(
            id="exec-p4-1",
            conversation_id="conv-p4-1",
            user_id="usr-p4-admin",
            workspace_id=ws_id,
            user_request="create issue",
            status="running",
        )
        db.add_all([user, ws, member, conv, exe])
        await db.commit()


@pytest.mark.asyncio
async def test_missing_token_on_real_repo_marks_approval_failed(tmp_path, monkeypatch):
    ws_id = "ws-p4-notoken"
    await _seed_p4_db(tmp_path, ws_id)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("MOCK_MODE", "false")

    async with db_module.AsyncSessionLocal() as db:
        appr = await approval_service.create_approval_request(
            db=db,
            execution_id="exec-p4-1",
            user_id="usr-p4-admin",
            workspace_id=ws_id,
            target_system="github",
            tool_name="create_issue",
            arguments={
                "owner": "adityabhagwat001",
                "repo": "Opspilot1",
                "title": "Real repo without token",
                "body": "Should fail truthfully",
                "labels": [],
            },
            action_summary="Create issue in adityabhagwat001/Opspilot1",
        )
        res = await approval_service.approve_and_execute(
            db=db, approval_id=appr.id, approver_user_id="usr-p4-admin"
        )
        await db.refresh(appr)

        assert res["status"] == "FAILED"
        assert appr.approval_status == "failed"
        assert res["execution_result"]["result_state"] in ("UNAUTHORIZED", "NOT_CONNECTED")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status_code,body_json,expected_state,expected_category",
    [
        (401, {"message": "Bad credentials"}, "UNAUTHORIZED", "UNAUTHENTICATED"),
        (403, {"message": "Resource not accessible by integration"}, "FORBIDDEN", "PERMISSION_DENIED"),
        (404, {"message": "Not Found"}, "FAILED", "RESOURCE_NOT_FOUND"),
        (422, {"message": "Validation Failed"}, "FAILED", "VALIDATION_ERROR"),
    ],
)
async def test_github_http_errors_reported_truthfully(tmp_path, monkeypatch, status_code, body_json, expected_state, expected_category):
    ws_id = f"ws-p4-err-{status_code}"
    await _seed_p4_db(tmp_path, ws_id)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_dummy_test_token_1234567890")
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("MOCK_MODE", "false")

    def fake_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=status_code, json=body_json)

    transport = httpx.MockTransport(fake_handler)
    monkeypatch.setattr(
        gh_server,
        "get_github_client",
        lambda token=None: httpx.AsyncClient(
            base_url="https://api.github.com",
            transport=transport,
            headers={"Authorization": "Bearer test"},
        ),
    )

    async with db_module.AsyncSessionLocal() as db:
        appr = await approval_service.create_approval_request(
            db=db,
            execution_id="exec-p4-1",
            user_id="usr-p4-admin",
            workspace_id=ws_id,
            target_system="github",
            tool_name="create_issue",
            arguments={
                "owner": "adityabhagwat001",
                "repo": "Opspilot1",
                "title": f"HTTP {status_code} check",
                "body": "Test error reporting",
                "labels": [],
            },
            action_summary="Create issue",
        )
        res = await approval_service.approve_and_execute(
            db=db, approval_id=appr.id, approver_user_id="usr-p4-admin"
        )
        await db.refresh(appr)

        assert res["status"] == "FAILED"
        assert appr.approval_status == "failed"
        assert res["execution_result"]["http_status"] == status_code
        assert res["execution_result"]["result_state"] == expected_state
        assert res["execution_result"]["error_category"] == expected_category
        assert body_json["message"] in res["execution_result"]["error"]


@pytest.mark.asyncio
async def test_github_201_create_issue_succeeds_with_verified_url(tmp_path, monkeypatch):
    ws_id = "ws-p4-ok"
    await _seed_p4_db(tmp_path, ws_id)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_dummy_test_token_1234567890")

    def fake_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/repos/adityabhagwat001/Opspilot1/issues"
        return httpx.Response(
            status_code=201,
            json={
                "number": 88,
                "title": "Verified Issue",
                "html_url": "https://github.com/adityabhagwat001/Opspilot1/issues/88",
                "created_at": "2026-12-07T17:20:00Z",
            },
        )

    transport = httpx.MockTransport(fake_handler)
    monkeypatch.setattr(
        gh_server,
        "get_github_client",
        lambda token=None: httpx.AsyncClient(
            base_url="https://api.github.com",
            transport=transport,
            headers={"Authorization": "Bearer test"},
        ),
    )

    async with db_module.AsyncSessionLocal() as db:
        appr = await approval_service.create_approval_request(
            db=db,
            execution_id="exec-p4-1",
            user_id="usr-p4-admin",
            workspace_id=ws_id,
            target_system="github",
            tool_name="create_issue",
            arguments={
                "owner": "adityabhagwat001",
                "repo": "Opspilot1",
                "title": "Verified Issue",
                "body": "Real API 201",
                "labels": ["bug"],
            },
            action_summary="Create verified issue",
        )
        res = await approval_service.approve_and_execute(
            db=db, approval_id=appr.id, approver_user_id="usr-p4-admin"
        )
        await db.refresh(appr)

        assert res["status"] == "SUCCESS"
        assert appr.approval_status == "succeeded"
        assert res["execution_result"]["data"]["issue_number"] == 88
        assert res["execution_result"]["data"]["html_url"] == "https://github.com/adityabhagwat001/Opspilot1/issues/88"
        assert res["execution_result"]["data"]["verified"] is True

