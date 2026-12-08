# OpsPilot Enterprise Security Audit & Architecture Summary

**Audit Scope:** Full-stack security audit and phased remediation (Phases 0–9) across FastAPI backend, SQLite/PostgreSQL storage, React/TypeScript frontend, LangGraph AI agent, FastMCP servers, and Docker deployment configuration.

---

## 1. Remediated Findings Summary

| Severity | Finding | Remediation Implemented | Status |
| :--- | :--- | :--- | :--- |
| **Critical** | Verification/reset tokens exposed in unauthenticated auth responses (`auth.py`) | Gated dev/test token fields behind `_is_test_mode()` (`PYTEST_CURRENT_TEST`); standardized resend responses | **FIXED (Phase 1)** |
| **Critical** | Cross-tenant `GITHUB_TOKEN` leakage via global `os.environ` & `.env` mutation (`github_ops.py`, `mcp_router.py`) | Replaced global env mutation with task-local `ContextVar` (`_workspace_github_token`) | **FIXED (Phase 1)** |
| **Critical** | GitHub webhook HMAC-SHA256 bypass when `X-Hub-Signature-256` omitted (`github_ops.py`) | Enforced fail-closed signature check (`401` on missing/invalid signature, `503` if secret unconfigured) | **FIXED (Phase 1)** |
| **Critical** | Hardcoded `admin@opspilot.internal` cross-tenant bypass & stale `user.role` RBAC checks (`deps.py`, `audit.py`, `approvals.py`) | Removed email bypass; enforced workspace-scoped `member.role` and `workspace_id` filters | **FIXED (Phase 2)** |
| **High** | Wildcard CORS `["*"]` with credentials, exposed `/docs`, & default seed passwords in production (`main.py`, `config.py`, `db.py`) | Restricted `ALLOWED_ORIGINS`, disabled `/docs` & default seeding in production, fail-fast secret validation | **FIXED (Phase 1)** |
| **High** | Missing JWT `iss`/`aud`/`jti`, `/logout` revocation, & password-reset session invalidation (`security.py`, `deps.py`, `auth.py`) | Enforced `iss`/`aud`/`jti`/`tv` claims, `RevokedToken` table, `POST /api/auth/logout`, and `token_version` bump | **FIXED (Phase 2)** |
| **High** | Plaintext `IntegrationConnection` tokens & plaintext verification/reset/invite tokens in DB (`models.py`, `auth.py`) | Added versioned `Fernet`/`MultiFernet` encryption (`enc:v1:`) with key rotation; SHA-256 hashed auth tokens | **FIXED (Phase 3)** |
| **High** | Frontend npm vulnerabilities (`react-router`, `follow-redirects`) | Patched via `npm audit fix` (`0` vulnerabilities remaining) | **FIXED (Phase 4)** |
| **Medium** | Missing OWASP headers, request size caps, global rate limit, & Markdown link sanitization (`main.py`, `nginx.conf`, `MarkdownMessage.tsx`) | Added CSP/HSTS/nosniff/DENY headers, 2 MB body cap (`413`), bounded rate limit (`429`), safe `href` check | **FIXED (Phase 4)** |
| **Medium** | Unbounded LLM/MCP untrusted data & missing defense-in-depth router write gate (`agent_graph.py`, `mcp_router.py`) | Added `<UNTRUSTED_EXTERNAL_DATA>` delimiters, secret redaction, scoped `thread_id`, timeouts, & write gate | **FIXED (Phase 5)** |
| **Medium** | Lack of structured logging, protected `/metrics`, & encrypted backup/restore verification | Added `JsonLogFormatter` with secret scrubbing, token-protected `/metrics`, & `backup_and_verify_restore.py` | **FIXED (Phase 6)** |

---

## 2. Unresolved / Infrastructure-Dependent Items
- **Exposed Credentials in Prior Git History & Local `.env`:** PostgreSQL URIs appeared in earlier commits (`dd5310b`, `61b259f`), and `.env` still has a placeholder `SECRET_KEY` and an expired/revoked `GITHUB_TOKEN` (`401`). **Action Required by Owner:** Rotate the Neon PostgreSQL password, set a unique 32+ char `SECRET_KEY` and `ENCRYPTION_KEY`, and supply a fresh `GITHUB_TOKEN` before production deployment.
- **Managed PostgreSQL + Redis + Load Balancer:** Required to scale beyond the single-node SQLite capacity (50 VUs) toward 1,000–10,000 concurrent users.

