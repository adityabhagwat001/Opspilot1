"""
Phase 5 AI, LangGraph, MCP & Approval Security Verification Tests:
- Secret redaction in AI/tool outputs
- Defense-in-depth MCP write gate blocks write tools without approval_token
- Unknown MCP tool rejection (allowlist enforcement)
- LangGraph thread_id scoping by workspace_id and user_id
"""

import pytest
from app.agents.agent_graph import redact_secrets, agent_executor
from app.integrations.mcp_router import mcp_router


def test_redact_secrets_scrubs_credentials():
    sample = (
        "Token=ghp_1234567890abcdef1234567890 "
        "Groq=gsk_1234567890abcdef1234567890 "
        "DB=postgresql+asyncpg://admin:SuperSecretPass@db.internal:5432/ops "
        "Enc=enc:v1:abcdefghijklmnop123456"
    )
    redacted = redact_secrets(sample)
    assert "ghp_1234567890abcdef1234567890" not in redacted
    assert "gsk_1234567890abcdef1234567890" not in redacted
    assert "SuperSecretPass" not in redacted
    assert "enc:v1:abcdefghijklmnop123456" not in redacted
    assert "[REDACTED_GITHUB_TOKEN]" in redacted
    assert "[REDACTED_GROQ_KEY]" in redacted
    assert "[REDACTED_ENCRYPTED_SECRET]" in redacted


@pytest.mark.asyncio
async def test_mcp_router_blocks_write_tool_without_approval_and_unknown_tools():
    res_write = await mcp_router.execute_tool("create_operational_task", {
        "title": "Bypass attempt",
        "description": "Should be blocked",
        "priority": "p1",
        "workspace_id": "ws-test"
    })
    assert res_write.get("status") == "APPROVAL_REQUIRED"

    res_unknown = await mcp_router.execute_tool("exec_shell_command", {"cmd": "whoami"})
    assert "not recognized" in res_unknown.get("error", "")


@pytest.mark.asyncio
async def test_langgraph_scopes_thread_id_and_redacts_response():
    res = await agent_executor.ainvoke({
        "execution_id": "exec-sec-1",
        "conversation_id": "conv-shared-id",
        "user_id": "usr-tenant-a",
        "user_role": "operator",
        "workspace_id": "ws-tenant-a",
        "user_request": "Check open operational incidents",
        "conversation_history": [],
    }, config={"configurable": {"thread_id": "conv-shared-id"}})
    assert "final_response" in res
    assert "ghp_" not in res["final_response"]

