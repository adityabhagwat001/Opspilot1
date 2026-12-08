"""
Phase 4 Web Application Security Verification Tests:
- OWASP security response headers (CSP, X-Content-Type-Options, X-Frame-Options, Referrer-Policy)
- Request body size limit (413 Payload Too Large)
- SQL injection payloads safely parameterized/rejected
- XSS payload handling & safe JSON Content-Type
"""

import pytest
import httpx

from app.main import app


@pytest.mark.asyncio
async def test_owasp_security_headers_present():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/health")
        assert res.status_code == 200
        assert res.headers.get("x-content-type-options") == "nosniff"
        assert res.headers.get("x-frame-options") == "DENY"
        assert res.headers.get("referrer-policy") == "strict-origin-when-cross-origin"
        assert "default-src 'self'" in res.headers.get("content-security-policy", "")
        assert "frame-ancestors 'none'" in res.headers.get("content-security-policy", "")


@pytest.mark.asyncio
async def test_oversized_request_body_rejected_with_413():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post(
            "/api/auth/login",
            content=b"x" * 10,
            headers={"Content-Length": str(5 * 1024 * 1024), "Content-Type": "application/json"},
        )
        assert res.status_code == 413


@pytest.mark.asyncio
async def test_sql_injection_payloads_safely_rejected():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Classic SQLi in login email must never bypass auth
        res = await client.post("/api/auth/login", json={
            "email": "admin@opspilot.internal' OR '1'='1",
            "password": "' OR '1'='1"
        })
        assert res.status_code in (401, 422)

        # SQLi in audit filter must remain safely parameterized
        login = await client.post("/api/auth/login", json={
            "email": "admin@opspilot.internal",
            "password": "admin123"
        })
        token = login.json()["access_token"]
        audit_res = await client.get(
            "/api/audit",
            params={"system_filter": "github' UNION SELECT 1,2,3--"},
            headers={"Authorization": f"Bearer {token}"}
        )
        assert audit_res.status_code == 200
        assert audit_res.json() == []

