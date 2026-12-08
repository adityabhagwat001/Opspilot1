"""
Phase 2 Truthfulness Tests — Intent Classification and LangGraph Routing:
- Reporting a failed operation (e.g. create_issue) routes to diagnose_failed_operation (read-only),
  inspects authorized ApprovalRequest history, and never stages create_pull_request or any write approval.
- Repo/CI/issue investigation prompts stay read-only unless explicit PR creation is requested.
- Hardcoded pydantic-settings / README.md PR planners are removed.
- Deterministic write-intent guard in execute_or_interrupt_node blocks write tools when intent != "action_proposal".
- Calendar event titles are grounded in the user request instead of hardcoded INC-101.
"""

import json
import datetime
import pytest
from app.core.config import settings
from app.agents.agent_graph import (
    agent_executor,
    execute_or_interrupt_node,
)
import app.core.db as db_module
from app.models.models import User, AgentConversation, AgentExecution, ApprovalRequest


@pytest.mark.asyncio
async def test_diagnose_failed_operation_reads_db_and_creates_no_write_proposal(tmp_path):
    db_file = tmp_path / "phase2_diag.db"
    db_module.configure_db_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    await db_module.init_system_db()
    try:
        async with db_module.AsyncSessionLocal() as db:
            user = User(
                id="usr-p2-1",
                email="p2@example.com",
                hashed_password="x",
                full_name="Phase2 User",
                role="operator",
                is_active=True,
            )
            conv = AgentConversation(
                id="conv-p2-seed",
                workspace_id="ws-p2",
                user_id="usr-p2-1",
                title="Seed Conv",
            )
            exec_row = AgentExecution(
                id="exec-p2-1",
                conversation_id="conv-p2-seed",
                user_id="usr-p2-1",
                workspace_id="ws-p2",
                user_request="create issue",
                status="failed",
            )
            approval = ApprovalRequest(
                id="appr-p2-failed-1",
                execution_id="exec-p2-1",
                requesting_user_id="usr-p2-1",
                workspace_id="ws-p2",
                target_system="github",
                tool_name="create_issue",
                target_resource="adityabhagwat001/Opspilot1",
                canonical_action_arguments="{}",
                action_summary="Create GitHub issue",
                action_hash="hash-p2-1",
                approval_status="failed",
                expires_at=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1),
                execution_result=json.dumps({"error": "WRITE_APPROVAL_REQUIRED: HMAC mismatch"}),
            )
            db.add_all([user, conv, exec_row, approval])
            await db.commit()

        result = await agent_executor.ainvoke(
            {
                "execution_id": "exec-p2-check",
                "conversation_id": "conv-p2-1",
                "user_id": "usr-p2-1",
                "user_role": "OPS_ENGINEER",
                "workspace_id": "ws-p2",
                "user_request": "Why did my create_issue request fail?",
                "conversation_history": [],
                "target_systems": [],
                "available_tools": [],
                "intent": "",
                "clarification_question": None,
                "planned_actions": [],
                "completed_actions": [],
                "pending_approval": None,
                "tool_results": [],
                "final_response": None,
                "execution_status": "started",
                "current_step": "",
                "errors": [],
            },
            config={"configurable": {"thread_id": "conv-p2-1"}},
        )

        assert result["intent"] == "diagnose_failed_operation"
        assert result["pending_approval"] is None
        assert result["execution_status"] == "completed"
        assert "create_issue" in result["final_response"]
        assert "WRITE_APPROVAL_REQUIRED: HMAC mismatch" in result["final_response"]
        assert "create_pull_request" not in result["final_response"]
    finally:
        db_module.configure_db_engine(settings.DATABASE_URL)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prompt",
    [
        "check my all repos and if it have any issue then show me",
        "Check the open issues in my repository and identify the highest-priority problems.",
        "fix the build",
        "solve issue",
    ],
)
async def test_readonly_and_fix_inquiry_prompts_never_stage_write_approvals(monkeypatch, prompt):
    from app.integrations import mcp_router as router_mod

    async def fake_execute_tool(tool_name, args):
        return {
            "status": "success",
            "result_state": "SUCCESS_WITH_DATA",
            "system": "github",
            "tool": tool_name,
            "data": {"total_returned": 1, "repositories": [{"full_name": "org/repo", "name": "repo"}], "issues": [], "workflow_runs": []},
        }

    monkeypatch.setattr(router_mod.mcp_router, "execute_tool", fake_execute_tool)

    result = await agent_executor.ainvoke(
        {
            "execution_id": f"exec-ro-{abs(hash(prompt))}",
            "conversation_id": f"conv-ro-{abs(hash(prompt))}",
            "user_id": "usr-p2-2",
            "user_role": "OPS_ENGINEER",
            "workspace_id": "ws-p2-ro",
            "user_request": prompt,
            "conversation_history": [],
            "target_systems": [],
            "available_tools": [],
            "intent": "",
            "clarification_question": None,
            "planned_actions": [],
            "completed_actions": [],
            "pending_approval": None,
            "tool_results": [],
            "final_response": None,
            "execution_status": "started",
            "current_step": "",
            "errors": [],
        },
        config={"configurable": {"thread_id": f"conv-ro-{abs(hash(prompt))}"}},
    )

    assert result["intent"] == "operational_query"
    assert result["pending_approval"] is None
    assert "pydantic-settings" not in (result.get("final_response") or "")


@pytest.mark.asyncio
async def test_execute_or_interrupt_guard_blocks_write_tool_for_non_write_intent():
    res = await execute_or_interrupt_node(
        {
            "intent": "operational_query",
            "workspace_id": "ws-p2-guard",
            "planned_actions": [
                {
                    "tool": "create_pull_request",
                    "system": "github",
                    "args": {"owner": "org", "repo": "repo", "title": "Unrequested PR"},
                    "is_write": True,
                }
            ],
            "tool_results": [],
            "completed_actions": [],
            "errors": [],
        }
    )

    assert res["pending_approval"] is None
    assert res["execution_status"] == "executed_read_tools"
    assert any("create_pull_request" in err for err in res["errors"])


@pytest.mark.asyncio
async def test_calendar_event_uses_request_grounded_title(monkeypatch):
    from app.integrations import mcp_router as router_mod

    async def fake_execute_tool(tool_name, args):
        return {
            "status": "success",
            "result_state": "SUCCESS_WITH_DATA",
            "system": "calendar",
            "tool": tool_name,
            "data": {"events": []},
        }

    monkeypatch.setattr(router_mod.mcp_router, "execute_tool", fake_execute_tool)

    result = await agent_executor.ainvoke(
        {
            "execution_id": "exec-cal-1",
            "conversation_id": "conv-cal-1",
            "user_id": "usr-p2-3",
            "user_role": "OPS_ENGINEER",
            "workspace_id": "ws-p2-cal",
            "user_request": "Schedule a deployment readiness review tomorrow at 10am",
            "conversation_history": [],
            "target_systems": [],
            "available_tools": [],
            "intent": "",
            "clarification_question": None,
            "planned_actions": [],
            "completed_actions": [],
            "pending_approval": None,
            "tool_results": [],
            "final_response": None,
            "execution_status": "started",
            "current_step": "",
            "errors": [],
        },
        config={"configurable": {"thread_id": "conv-cal-1"}},
    )

    assert result["intent"] == "action_proposal"
    assert result["pending_approval"] is not None
    assert result["pending_approval"]["tool_name"] == "create_calendar_event"
    title = result["pending_approval"]["arguments"]["title"]
    assert "INC-101" not in title
    assert "deployment readiness review" in title.lower()
