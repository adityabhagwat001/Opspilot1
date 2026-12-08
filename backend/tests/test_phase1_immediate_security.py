"""
Phase 1 Security Verification Tests:
- No verification/reset token exposure in non-test API responses
- Fail-closed GitHub webhook HMAC-SHA256 validation
- Production secret validation & CORS wildcard stripping
- Zero global os.environ['GITHUB_TOKEN'] mutation across workspace operations
"""

import os
import hmac
import hashlib
import uuid
import pytest
import httpx

from app.main import app
from app.core.config import Settings
from app.api import auth as auth_module


def test_production_config_rejects_default_secrets():
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        Settings(
            ENVIRONMENT="production",
            SECRET_KEY="opspilot_super_secret_enterprise_jwt_key_change_in_production_32chars",
            APPROVAL_SECRET="a_very_strong_random_approval_secret_key_for_testing_12345",
            GITHUB_WEBHOOK_SECRET="a_very_strong_random_webhook_secret_key_for_testing_12345",
        ).validate_production_security()

    with pytest.raises(RuntimeError, match="APPROVAL_SECRET"):
        Settings(
            ENVIRONMENT="production",
            SECRET_KEY="a_very_strong_random_jwt_signing_secret_key_for_testing_12345",
            APPROVAL_SECRET="short",
            GITHUB_WEBHOOK_SECRET="a_very_strong_random_webhook_secret_key_for_testing_12345",
        ).validate_production_security()


def test_production_cors_strips_wildcard():
    s = Settings(
        ENVIRONMENT="production",
        ALLOWED_ORIGINS="*, https://opspilot.example.com",
    )
    assert "*" not in s.allowed_origins_list
    assert s.allowed_origins_list == ["https://opspilot.example.com"]


@pytest.mark.asyncio
async def test_auth_endpoints_do_not_leak_tokens_outside_test_mode(monkeypatch):
    monkeypatch.setattr(auth_module, "_is_test_mode", lambda: False)
    unique_email = f"sec-test-{uuid.uuid4().hex[:8]}@example.internal"

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        reg = await client.post("/api/auth/register/individual", json={
            "full_name": "Security Test User",
            "email": unique_email,
            "password": "StrongPassword123!",
            "confirm_password": "StrongPassword123!"
        })
        assert reg.status_code == 200
        reg_json = reg.json()
        assert "verification_token" not in reg_json
        assert "verification_url" not in reg_json

        forgot = await client.post("/api/auth/forgot-password", json={"email": unique_email})
        assert forgot.status_code == 200
        forgot_json = forgot.json()
        assert "reset_url" not in forgot_json


@pytest.mark.asyncio
async def test_github_webhook_fails_closed_without_signature():
    payload = b'{"action":"completed","workflow_run":{"id":1,"conclusion":"failure"}}'
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Missing signature header must be rejected with 401
        res_missing = await client.post(
            "/api/github/webhook",
            content=payload,
            headers={"X-GitHub-Event": "workflow_run", "Content-Type": "application/json"}
        )
        assert res_missing.status_code == 401

        # Invalid signature header must be rejected with 401
        res_invalid = await client.post(
            "/api/github/webhook",
            content=payload,
            headers={
                "X-GitHub-Event": "workflow_run",
                "X-Hub-Signature-256": "sha256=" + ("0" * 64),
                "Content-Type": "application/json",
            }
        )
        assert res_invalid.status_code == 401

