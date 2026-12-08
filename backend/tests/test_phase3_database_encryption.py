"""
Phase 3 Database Security & Encryption Verification Tests:
- Application-level authenticated encryption at rest ('enc:v1:') for integration secrets
- Key rotation via ENCRYPTION_PREVIOUS_KEYS / MultiFernet
- Legacy plaintext backward compatibility on IntegrationConnection.details
- Verification & reset tokens stored as SHA-256 digests (never plaintext)
- Production config requires ENCRYPTION_KEY
- /readyz database health check endpoint
"""

import json
import uuid
import pytest
import httpx
from sqlalchemy import select

from app.main import app
from app.core.config import settings, Settings
from app.core.db import AsyncSessionLocal
from app.core.encryption import (
    ENC_PREFIX,
    encrypt_secret,
    decrypt_secret,
    rotate_encrypted_secret,
)
from app.core.security import hash_token
from app.models.models import User, IntegrationConnection


def test_production_requires_encryption_key():
    with pytest.raises(RuntimeError, match="ENCRYPTION_KEY"):
        Settings(
            ENVIRONMENT="production",
            SECRET_KEY="a_very_strong_random_jwt_signing_secret_key_for_testing_12345",
            APPROVAL_SECRET="a_very_strong_random_approval_secret_key_for_testing_12345",
            GITHUB_WEBHOOK_SECRET="a_very_strong_random_webhook_secret_key_for_testing_12345",
            ENCRYPTION_KEY="",
        ).validate_production_security()


def test_encryption_at_rest_and_key_rotation(monkeypatch):
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", "primary-key-v1-for-unit-test-32chars!")
    monkeypatch.setattr(settings, "ENCRYPTION_PREVIOUS_KEYS", "")

    secret = "ghp_syntheticTestTokenValue1234567890"
    ct = encrypt_secret(secret)
    assert ct.startswith(ENC_PREFIX)
    assert secret not in ct
    assert decrypt_secret(ct) == secret

    # Rotate to a new primary key while keeping previous key
    monkeypatch.setattr(settings, "ENCRYPTION_PREVIOUS_KEYS", "primary-key-v1-for-unit-test-32chars!")
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", "rotated-key-v2-for-unit-test-32chars!")
    assert decrypt_secret(ct) == secret

    rotated = rotate_encrypted_secret(ct)
    assert rotated.startswith(ENC_PREFIX)
    assert rotated != ct
    assert decrypt_secret(rotated) == secret


def test_integration_connection_encrypts_tokens_and_reads_legacy():
    conn = IntegrationConnection(workspace_id="ws-test", provider="github")
    conn.set_details({"login": "octocat", "token": "ghp_secretTokenForStorageTest"})
    raw_json = json.loads(conn.details_json)
    assert raw_json["token"].startswith(ENC_PREFIX)
    assert "ghp_secretTokenForStorageTest" not in conn.details_json
    assert conn.token == "ghp_secretTokenForStorageTest"

    # Legacy plaintext row remains readable
    legacy = IntegrationConnection(
        workspace_id="ws-test",
        provider="github",
        details_json=json.dumps({"login": "legacy", "token": "ghp_legacyPlaintext"})
    )
    assert legacy.token == "ghp_legacyPlaintext"


@pytest.mark.asyncio
async def test_auth_tokens_hashed_at_rest_and_readyz_healthy():
    suffix = uuid.uuid4().hex[:8]
    email = f"enc-auth-{suffix}@example.internal"

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        ready = await client.get("/readyz")
        assert ready.status_code == 200
        assert ready.json()["status"] == "ready"

        reg = await client.post("/api/auth/register/individual", json={
            "full_name": "Hashed Token User",
            "email": email,
            "password": "StrongPassword123!",
            "confirm_password": "StrongPassword123!"
        })
        assert reg.status_code == 200
        raw_v_token = reg.json()["verification_token"]

        # DB must store SHA-256 digest, NOT raw token
        async with AsyncSessionLocal() as db:
            u = (await db.execute(select(User).where(User.email == email))).scalar_one()
            assert u.verification_token != raw_v_token
            assert u.verification_token == hash_token(raw_v_token)

        # Verification with raw token still succeeds
        ver = await client.post("/api/auth/verify-email", json={"token": raw_v_token})
        assert ver.status_code == 200

