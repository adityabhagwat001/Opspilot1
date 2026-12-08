"""
Phase 6 Monitoring, Backups & Recovery Verification Tests:
- Structured JSON log formatter emits valid JSON and redacts secrets
- X-Request-ID correlation header propagated on responses
- /metrics endpoint protected in production when METRICS_TOKEN is missing/wrong
- Encrypted backup + isolated restore verification succeeds against opspilot_system.db
"""

import json
import logging
import os
import sys
import tempfile
import pytest
import httpx

from app.main import app
from app.core.config import settings
from app.core.logging_config import JsonLogFormatter, request_id_var

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "scripts"))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

from backup_and_verify_restore import create_encrypted_backup, verify_isolated_restore


def test_structured_json_log_redacts_secrets():
    formatter = JsonLogFormatter()
    tok = request_id_var.set("req-test-123")
    try:
        record = logging.LogRecord(
            name="opspilot.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Auth failed with token=ghp_1234567890abcdef1234567890 password=MySecretPassword",
            args=(),
            exc_info=None,
        )
        formatted = formatter.format(record)
        parsed = json.loads(formatted)
        assert parsed["request_id"] == "req-test-123"
        assert "ghp_1234567890abcdef1234567890" not in parsed["message"]
        assert "MySecretPassword" not in parsed["message"]
        assert "[REDACTED" in parsed["message"]
    finally:
        request_id_var.reset(tok)


@pytest.mark.asyncio
async def test_request_id_and_metrics_protection(monkeypatch):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/health", headers={"X-Request-ID": "corr-abc-999"})
        assert res.status_code == 200
        assert res.headers.get("x-request-id") == "corr-abc-999"

        # Metrics accessible in dev when METRICS_TOKEN not set
        m_dev = await client.get("/metrics")
        assert m_dev.status_code == 200
        assert "opspilot_requests_total" in m_dev.text

        # Metrics blocked in production without matching bearer token
        monkeypatch.setattr(settings, "ENVIRONMENT", "production")
        monkeypatch.setenv("METRICS_TOKEN", "prod-metrics-secret-token")
        m_unauth = await client.get("/metrics")
        assert m_unauth.status_code == 403

        m_auth = await client.get("/metrics", headers={"Authorization": "Bearer prod-metrics-secret-token"})
        assert m_auth.status_code == 200
        assert "opspilot_db_ready" in m_auth.text


def test_encrypted_backup_and_isolated_restore_verification():
    with tempfile.TemporaryDirectory() as tmpdir:
        enc_path = create_encrypted_backup(tmpdir)
        assert enc_path.endswith(".db.enc")
        with open(enc_path, "rb") as f:
            raw_bytes = f.read()
        # Encrypted backup must not start with SQLite magic header
        assert not raw_bytes.startswith(b"SQLite format 3")

        report = verify_isolated_restore(enc_path)
        assert report["status"] == "VERIFIED"
        assert report["integrity"] == "ok"
        assert report["table_counts"]["users"] >= 1
        assert report["table_counts"]["workspaces"] >= 1
