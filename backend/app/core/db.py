"""
OpsPilot Core Database Initialization and Session Factory
"""

import json
import datetime
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy import select, text, event
from app.core.config import settings
from app.core.security import hash_password
from app.models.models import Base, User, Workspace, WorkspaceMember, IntegrationConnection


def _build_engine(db_url: str):
    kwargs = {"echo": False, "pool_pre_ping": True}
    if db_url.startswith("postgresql"):
        connect_args = {"timeout": 10, "command_timeout": 30}
        if settings.DB_SSL_MODE == "require" and "ssl=" not in db_url:
            connect_args["ssl"] = "require"
        kwargs.update({
            "pool_size": settings.DB_POOL_SIZE,
            "max_overflow": settings.DB_MAX_OVERFLOW,
            "pool_timeout": 30,
            "pool_recycle": 1800,
            "connect_args": connect_args,
        })
    eng = create_async_engine(db_url, **kwargs)
    if db_url.startswith("sqlite"):
        @event.listens_for(eng.sync_engine, "connect")
        def _set_sqlite_pragmas(dbapi_conn, _connection_record):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.close()
    return eng


engine = _build_engine(settings.DATABASE_URL)
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

def configure_db_engine(db_url: str):
    global engine, AsyncSessionLocal
    engine = _build_engine(db_url)
    AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def check_db_health() -> bool:
    try:
        async with AsyncSessionLocal() as session:
            await session.execute(text("SELECT 1"))
        return True
    except Exception:
        return False

async def get_db():
    async with AsyncSessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()

async def init_system_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        
        def _migrate(sync_conn):
            from sqlalchemy import text
            for tbl, col, typ in [
                ("approval_requests", "target_resource", "VARCHAR(255)"),
                ("approval_requests", "nonce", "VARCHAR(64)"),
                ("audit_logs", "execution_id", "VARCHAR(50)"),
                ("audit_logs", "correlation_id", "VARCHAR(64)"),
                ("workflow_failures", "root_cause", "TEXT"),
                ("workflow_failures", "workflow_id", "VARCHAR(50)"),
                ("workflow_failures", "html_url", "VARCHAR(255)"),
                ("fix_proposals", "pr_number", "INTEGER"),
                ("fix_proposals", "pr_state", "VARCHAR(30) DEFAULT 'NOT_CREATED'"),
                ("fix_proposals", "test_results_json", "TEXT"),
                ("fix_proposals", "resolution_status", "VARCHAR(30) DEFAULT 'NOT_VERIFIED'"),
                ("fix_proposals", "merge_commit_sha", "VARCHAR(64)"),
                ("fix_proposals", "merged_at", "DATETIME"),
                ("fix_proposals", "verified_at", "DATETIME"),
                ("fix_proposals", "verification_details_json", "TEXT"),
                ("workflow_failures", "analysis_status", "VARCHAR(30) DEFAULT 'NOT_ANALYZED'"),
                ("workflow_failures", "structured_analysis_json", "TEXT"),
                ("workflow_failures", "resolution_status", "VARCHAR(30) DEFAULT 'NOT_VERIFIED'"),
                ("workflow_failures", "resolution_evidence_json", "TEXT"),
                ("workflow_failures", "resolution_verified_at", "DATETIME"),
                ("audit_logs", "proposal_id", "VARCHAR(50)"),
                ("audit_logs", "failure_id", "VARCHAR(50)"),
                ("audit_logs", "repo_full_name", "VARCHAR(200)"),
                ("audit_logs", "solution_history_json", "TEXT"),
                ("in_app_notifications", "user_id", "VARCHAR(50)"),
                ("users", "is_verified", "BOOLEAN DEFAULT 0"),
                ("users", "verification_token", "VARCHAR(100)"),
                ("users", "verification_token_expires_at", "DATETIME"),
                ("users", "reset_password_token", "VARCHAR(100)"),
                ("users", "reset_password_token_expires_at", "DATETIME"),
                ("users", "account_type", "VARCHAR(20) DEFAULT 'individual'"),
                ("users", "account_status", "VARCHAR(30) DEFAULT 'active'"),
                ("users", "company_name", "VARCHAR(100)"),
                ("users", "token_version", "INTEGER DEFAULT 1"),
                ("users", "mfa_enabled", "BOOLEAN DEFAULT 0"),
                ("users", "mfa_secret_encrypted", "TEXT"),
                ("users", "mfa_recovery_codes_json", "TEXT"),
                ("users", "last_login_at", "DATETIME"),
                ("users", "updated_at", "DATETIME"),
                ("workspaces", "company_email", "VARCHAR(150)"),
                ("workspaces", "website", "VARCHAR(255)"),
                ("workspaces", "industry", "VARCHAR(100)"),
                ("workspaces", "official_domain", "VARCHAR(150)"),
                ("workspaces", "verification_status", "VARCHAR(30) DEFAULT 'verified'"),
                ("workspaces", "verified_at", "DATETIME"),
                ("workspaces", "admin_authority_verified", "BOOLEAN DEFAULT 0"),
                ("workspaces", "owner_user_id", "VARCHAR(50)"),
                ("workspaces", "status", "VARCHAR(30) DEFAULT 'active'"),
                ("workspaces", "updated_at", "DATETIME"),
                ("workspace_members", "membership_status", "VARCHAR(30) DEFAULT 'active'"),
                ("workspace_members", "invited_by_user_id", "VARCHAR(50)"),
                ("workspace_members", "joined_at", "DATETIME"),
                ("workspace_members", "deactivated_at", "DATETIME"),
                ("workspace_members", "deactivated_by_user_id", "VARCHAR(50)"),
                ("workspace_members", "deactivation_reason", "VARCHAR(255)"),
                ("workspace_invitations", "employee_name", "VARCHAR(100)"),
                ("workspace_invitations", "hr_record_confirmed", "BOOLEAN DEFAULT 0"),
                ("workspace_invitations", "accepted_at", "DATETIME"),
                ("workspace_invitations", "revoked_at", "DATETIME"),
                ("workspace_invitations", "token_hash", "VARCHAR(64)")
            ]:
                try:
                    sync_conn.execute(text(f"ALTER TABLE {tbl} ADD COLUMN {col} {typ}"))
                except Exception:
                    pass
            try:
                sync_conn.execute(text("UPDATE users SET is_verified = 1 WHERE is_verified IS NULL OR email IN ('admin@opspilot.internal', 'operator@opspilot.internal')"))
                sync_conn.execute(text("UPDATE users SET account_status = 'active' WHERE account_status IS NULL"))
                sync_conn.execute(text("UPDATE workspaces SET status = 'active' WHERE status IS NULL"))
                sync_conn.execute(text("UPDATE workspaces SET verification_status = 'verified' WHERE verification_status IS NULL"))
                sync_conn.execute(text("UPDATE workspace_members SET membership_status = 'active' WHERE membership_status IS NULL"))
            except Exception:
                pass
        await conn.run_sync(_migrate)

    async with AsyncSessionLocal() as session:
        # Check if default workspace exists
        ws_stmt = select(Workspace).where(Workspace.id == "default-ops")
        ws = (await session.execute(ws_stmt)).scalar_one_or_none()
        if not ws:
            ws = Workspace(
                id="default-ops",
                name="Primary Operations Workspace",
                slug="primary-ops"
            )
            session.add(ws)

        # Seed default demo accounts ONLY in non-production environments
        if not settings.is_production:
            # Check default admin user
            admin_stmt = select(User).where(User.email == "admin@opspilot.internal")
            admin = (await session.execute(admin_stmt)).scalar_one_or_none()
            if not admin:
                admin = User(
                    id="usr-admin-01",
                    email="admin@opspilot.internal",
                    full_name="Enterprise Admin",
                    hashed_password=hash_password("admin123"),
                    role="admin",
                    is_active=True,
                    is_verified=True,
                    account_type="individual"
                )
                session.add(admin)
            else:
                admin.is_verified = True

            # Check default operator user
            operator_stmt = select(User).where(User.email == "operator@opspilot.internal")
            operator = (await session.execute(operator_stmt)).scalar_one_or_none()
            if not operator:
                operator = User(
                    id="usr-operator-01",
                    email="operator@opspilot.internal",
                    full_name="Lead DevOps Operator",
                    hashed_password=hash_password("operator123"),
                    role="operator",
                    is_active=True,
                    is_verified=True,
                    account_type="individual"
                )
                session.add(operator)
            else:
                operator.is_verified = True

            # Ensure workspace memberships exist
            for u_id, u_role in [("usr-admin-01", "admin"), ("usr-operator-01", "operator")]:
                mem_stmt = select(WorkspaceMember).where(
                    WorkspaceMember.workspace_id == "default-ops",
                    WorkspaceMember.user_id == u_id
                )
                existing_mem = (await session.execute(mem_stmt)).scalar_one_or_none()
                if not existing_mem:
                    session.add(WorkspaceMember(
                        workspace_id="default-ops",
                        user_id=u_id,
                        role=u_role
                    ))

        # Ensure default connections are registered
        for provider, name in [
            ("postgresql", "PostgreSQL Operations DB (FastMCP)"),
            ("github", "GitHub Enterprise Integration (FastMCP)"),
            ("email", "Enterprise Mail Integration (FastMCP)"),
            ("calendar", "Enterprise Calendar Integration (FastMCP)")
        ]:
            conn_stmt = select(IntegrationConnection).where(
                IntegrationConnection.workspace_id == "default-ops",
                IntegrationConnection.provider == provider
            )
            existing = (await session.execute(conn_stmt)).scalars().first()
            if not existing:
                conn_rec = IntegrationConnection(
                    workspace_id="default-ops",
                    provider=provider,
                    status="connected",
                    details_json=json.dumps({"name": name, "verified_at": datetime.datetime.now(datetime.timezone.utc).isoformat() + "Z"})
                )
                session.add(conn_rec)

        await session.commit()
