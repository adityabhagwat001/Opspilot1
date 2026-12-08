"""
Phase 1 Truthfulness & Empty-Result Verification Tests:
- Zero discovered repositories NEVER produces a healthy verdict
- Failed repository discovery (UNAUTHORIZED/NOT_CONNECTED) NEVER becomes a successful empty result
- Explicit result_state values (SUCCESS_WITH_DATA, SUCCESS_EMPTY, UNAUTHORIZED, NOT_CONNECTED, RATE_LIMITED)
- No fabricated 'Auth service connection pool saturation' or 'pydantic-settings' claims from unrelated prompts
"""

import pytest
from mcp_servers.envelope import create_success_envelope, create_error_envelope
from app.agents.agent_graph import agent_executor, extract_incident_from_history


def test_mcp_envelope_distinguishes_empty_from_failed_results():
    ok_data = create_success_envelope("github", "list_repositories", {"total_returned": 1, "repositories": [{"name": "r1"}]})
    assert ok_data["result_state"] == "SUCCESS_WITH_DATA"

    ok_empty = create_success_envelope("github", "list_repositories", {"total_returned": 0, "repositories": []})
    assert ok_empty["result_state"] == "SUCCESS_EMPTY"

    err_unauth = create_error_envelope("github", "list_repositories", "Bad credentials", error_category="UNAUTHENTICATED", http_status=401)
    assert err_unauth["result_state"] == "UNAUTHORIZED"

    err_not_conn = create_error_envelope("github", "list_repositories", "GITHUB_AUTH_REQUIRED: not configured", error_category="UNAUTHENTICATED")
    assert err_not_conn["result_state"] == "NOT_CONNECTED"

    err_rate = create_error_envelope("github", "list_repositories", "API rate limit exceeded", error_category="RATE_LIMITED", http_status=403)
    assert err_rate["result_state"] == "RATE_LIMITED"


def test_extract_incident_from_history_never_fabricates_connection_pool_saturation():
    res = extract_incident_from_history([], "Why did my auth issue fail?")
    assert res is None

    res_inc = extract_incident_from_history([], "Check INC-402 in auth service")
    assert res_inc is not None
    assert res_inc["id"] == "INC-402"
    assert "connection pool saturation" not in res_inc["title"].lower()


@pytest.mark.asyncio
async def test_zero_or_failed_repo_discovery_never_claims_healthy(monkeypatch):
    from app.integrations import mcp_router as router_mod

    async def fake_execute_tool(tool_name, args):
        if tool_name == "list_repositories":
            return create_error_envelope(
                system="github",
                tool="list_repositories",
                error="GitHub API error (401): Bad credentials",
                error_category="UNAUTHENTICATED",
                http_status=401,
            )
        return create_error_envelope(system="github", tool=tool_name, error="Unauthorized", error_category="UNAUTHENTICATED", http_status=401)

    monkeypatch.setattr(router_mod.mcp_router, "execute_tool", fake_execute_tool)

    res = await agent_executor.ainvoke({
        "execution_id": "exec-truth-1",
        "conversation_id": "conv-truth-1",
        "user_id": "usr-admin-01",
        "user_role": "admin",
        "workspace_id": "ws-truth-test",
        "user_request": "Check all my repositories for any errors or issues.",
        "conversation_history": [],
    })
    resp_text = res["final_response"]
    assert "Repository assessment could not be completed" in resp_text
    assert "Repositories discovered:** 0" in resp_text
    assert "CI/CD status:** Unknown" in resp_text
    assert "No active errors detected" not in resp_text
    assert "healthy and operational" not in resp_text
    assert "No remediation request has been created" in resp_text

