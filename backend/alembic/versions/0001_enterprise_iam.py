"""Add Enterprise IAM tables and columns

Revision ID: 0001_enterprise_iam
Revises:
Create Date: 2026-12-08
"""

from alembic import op
import sqlalchemy as sa

revision = "0001_enterprise_iam"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "organization_domains",
        sa.Column("id", sa.String(length=50), primary_key=True),
        sa.Column("workspace_id", sa.String(length=50), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("domain", sa.String(length=150), nullable=False),
        sa.Column("verification_status", sa.String(length=30), nullable=False, server_default="pending"),
        sa.Column("verification_method", sa.String(length=30), nullable=False, server_default="dns_txt"),
        sa.Column("dns_challenge_token", sa.String(length=128), unique=True, nullable=True),
        sa.Column("verified_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_organization_domains_workspace_id", "organization_domains", ["workspace_id"])
    op.create_index("ix_organization_domains_domain", "organization_domains", ["domain"])

    op.create_table(
        "auth_sessions",
        sa.Column("id", sa.String(length=50), primary_key=True),
        sa.Column("user_id", sa.String(length=50), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("workspace_id", sa.String(length=50), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("refresh_token_hash", sa.String(length=64), unique=True, nullable=False),
        sa.Column("mfa_verified", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("user_agent", sa.String(length=255), nullable=True),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_reason", sa.String(length=120), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])
    op.create_index("ix_auth_sessions_workspace_id", "auth_sessions", ["workspace_id"])
    op.create_index("ix_auth_sessions_refresh_token_hash", "auth_sessions", ["refresh_token_hash"])

    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(sa.Column("mfa_enabled", sa.Boolean(), nullable=False, server_default=sa.text("0")))
        batch_op.add_column(sa.Column("mfa_secret_encrypted", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("mfa_recovery_codes_json", sa.Text(), nullable=True))

    with op.batch_alter_table("workspaces") as batch_op:
        batch_op.add_column(sa.Column("official_domain", sa.String(length=150), nullable=True))
        batch_op.add_column(sa.Column("verification_status", sa.String(length=30), nullable=False, server_default="verified"))
        batch_op.add_column(sa.Column("verified_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("admin_authority_verified", sa.Boolean(), nullable=False, server_default=sa.text("0")))
        batch_op.add_column(sa.Column("owner_user_id", sa.String(length=50), nullable=True))

    with op.batch_alter_table("workspace_members") as batch_op:
        batch_op.add_column(sa.Column("membership_status", sa.String(length=30), nullable=False, server_default="active"))
        batch_op.add_column(sa.Column("invited_by_user_id", sa.String(length=50), nullable=True))
        batch_op.add_column(sa.Column("joined_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("deactivated_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("deactivated_by_user_id", sa.String(length=50), nullable=True))
        batch_op.add_column(sa.Column("deactivation_reason", sa.String(length=255), nullable=True))

    with op.batch_alter_table("workspace_invitations") as batch_op:
        batch_op.add_column(sa.Column("employee_name", sa.String(length=100), nullable=True))
        batch_op.add_column(sa.Column("hr_record_confirmed", sa.Boolean(), nullable=False, server_default=sa.text("0")))
        batch_op.add_column(sa.Column("accepted_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("revoked_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("workspace_invitations") as batch_op:
        batch_op.drop_column("revoked_at")
        batch_op.drop_column("accepted_at")
        batch_op.drop_column("hr_record_confirmed")
        batch_op.drop_column("employee_name")

    with op.batch_alter_table("workspace_members") as batch_op:
        batch_op.drop_column("deactivation_reason")
        batch_op.drop_column("deactivated_by_user_id")
        batch_op.drop_column("deactivated_at")
        batch_op.drop_column("joined_at")
        batch_op.drop_column("invited_by_user_id")
        batch_op.drop_column("membership_status")

    with op.batch_alter_table("workspaces") as batch_op:
        batch_op.drop_column("owner_user_id")
        batch_op.drop_column("admin_authority_verified")
        batch_op.drop_column("verified_at")
        batch_op.drop_column("verification_status")
        batch_op.drop_column("official_domain")

    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_column("mfa_recovery_codes_json")
        batch_op.drop_column("mfa_secret_encrypted")
        batch_op.drop_column("mfa_enabled")

    op.drop_table("auth_sessions")
    op.drop_table("organization_domains")
