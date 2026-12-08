"""
OpsPilot Standardized Typed MCP Response Envelope
Provides structured, truthful telemetry across all custom FastMCP tools.
"""

import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

def utc_iso_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat() + "Z"

class MCPEnvelope(BaseModel):
    success: bool = True
    system: str  # "postgresql" | "github" | "email" | "calendar"
    tool: str
    is_write: bool = False
    requires_approval: bool = False
    result_state: str = "SUCCESS_WITH_DATA"  # SUCCESS_WITH_DATA, SUCCESS_EMPTY, PARTIAL_SUCCESS, NOT_CONNECTED, UNAUTHORIZED, FORBIDDEN, RATE_LIMITED, TIMEOUT, SERVICE_UNAVAILABLE, FAILED, UNKNOWN
    http_status: Optional[int] = None
    data_completeness: str = "complete"  # complete, partial, unavailable
    data: Any = None
    resource_ids_urls: List[str] = Field(default_factory=list)
    error: Optional[str] = None
    error_category: Optional[str] = None  # "UNAUTHENTICATED", "NOT_FOUND", "PERMISSION_DENIED", "VALIDATION", "APPROVAL_REQUIRED", "RATE_LIMITED", "TIMEOUT", "SERVICE_UNAVAILABLE", "PROVIDER_ERROR"
    source_mode: str = "live_provider"  # "live_provider" | "mock_sandbox"
    timestamp: str = Field(default_factory=utc_iso_now)
    retryable: bool = False


def _infer_success_state(data: Any) -> str:
    if data is None:
        return "SUCCESS_EMPTY"
    if isinstance(data, list):
        return "SUCCESS_WITH_DATA" if len(data) > 0 else "SUCCESS_EMPTY"
    if isinstance(data, dict):
        for key in ("repositories", "issues", "runs", "workflow_runs", "pull_requests", "commits", "incidents", "tasks", "messages", "matches", "events", "rows"):
            if key in data and isinstance(data[key], list):
                return "SUCCESS_WITH_DATA" if len(data[key]) > 0 else "SUCCESS_EMPTY"
        if data.get("total_returned") == 0 or data.get("count") == 0:
            return "SUCCESS_EMPTY"
    return "SUCCESS_WITH_DATA"


def _infer_error_state(error_category: str, error: str, http_status: Optional[int]) -> str:
    cat = (error_category or "").upper()
    err_low = (error or "").lower()
    if "GITHUB_AUTH_REQUIRED" in (error or "") or "not configured" in err_low:
        return "NOT_CONNECTED"
    if http_status == 401 or cat == "UNAUTHENTICATED":
        return "UNAUTHORIZED"
    if http_status == 429 or cat == "RATE_LIMITED" or "rate limit" in err_low:
        return "RATE_LIMITED"
    if http_status == 403 or cat == "PERMISSION_DENIED":
        return "FORBIDDEN"
    if cat == "TIMEOUT" or "timed out" in err_low:
        return "TIMEOUT"
    if http_status == 503 or cat == "SERVICE_UNAVAILABLE":
        return "SERVICE_UNAVAILABLE"
    return "FAILED"


def create_success_envelope(
    system: str,
    tool: str,
    data: Any,
    is_write: bool = False,
    resource_ids_urls: Optional[List[str]] = None,
    source_mode: str = "live_provider",
    result_state: Optional[str] = None,
    data_completeness: str = "complete",
) -> Dict[str, Any]:
    return MCPEnvelope(
        success=True,
        system=system,
        tool=tool,
        is_write=is_write,
        requires_approval=is_write,
        result_state=result_state or _infer_success_state(data),
        data_completeness=data_completeness,
        data=data,
        resource_ids_urls=resource_ids_urls or [],
        source_mode=source_mode,
        retryable=False
    ).model_dump()


def create_error_envelope(
    system: str,
    tool: str,
    error: str,
    error_category: str = "PROVIDER_ERROR",
    is_write: bool = False,
    source_mode: str = "live_provider",
    retryable: bool = False,
    http_status: Optional[int] = None,
    result_state: Optional[str] = None,
) -> Dict[str, Any]:
    return MCPEnvelope(
        success=False,
        system=system,
        tool=tool,
        is_write=is_write,
        requires_approval=is_write,
        result_state=result_state or _infer_error_state(error_category, error, http_status),
        http_status=http_status,
        data_completeness="unavailable",
        error=error,
        error_category=error_category,
        source_mode=source_mode,
        retryable=retryable
    ).model_dump()
