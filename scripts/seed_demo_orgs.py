"""
Repeatable Development / Demo Seed Script
Creates two independent synthetic organizations with Admin, DevOps Operator, and Viewer roles:
  1. Acme Technologies Demo (acme.example)
  2. Nova Systems Demo (nova.example)

Strictly refuses to run in production (`ENVIRONMENT=production`).
"""

import os
import sys
import uuid
import asyncio
import argparse
from typing import Optional

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
BACKEND_ROOT = os.path.join(PROJECT_ROOT, "backend")
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from sqlalchemy import select, delete
from app.core.config import settings
from app.core.db import AsyncSessionLocal, init_system_db
from app.core.security import hash_password
from app.models.models import (
    User,
    Workspace,
    WorkspaceMember,
    OrganizationDomain,
    IntegrationConnection,
    utc_now,
)

DEMO_ORGS = [
    {
        "workspace_id": "ws-demo-acme",
        "name": "Acme Technologies Demo",
        "slug": "acme-technologies-demo",
        "domain": "acme.example",
        "users": [
            {"id": "usr-demo-acme-admin", "email": "admin@acme.example", "name": "Alice Acme (Admin)", "role": "admin"},
            {"id": "usr-demo-acme-op", "email": "operator@acme.example", "name": "Bob Acme (Operator)", "role": "operator"},
            {"id": "usr-demo-acme-view", "email": "viewer@acme.example", "name": "Carol Acme (Viewer)", "role": "viewer"},
        ],
    },
    {
        "workspace_id": "ws-demo-nova",
        "name": "Nova Systems Demo",
        "slug": "nova-systems-demo",
        "domain": "nova.example",
        "users": [
            {"id": "usr-demo-nova-admin", "email": "admin@nova.example", "name": "Dan Nova (Admin)", "role": "admin"},
            {"id": "usr-demo-nova-op", "email": "operator@nova.example", "name": "Eve Nova (Operator)", "role": "operator"},
            {"id": "usr-demo-nova-view", "email": "viewer@nova.example", "name": "Frank Nova (Viewer)", "role": "viewer"},
        ],
    },
]


def _guard_non_production() -> None:
    if settings.is_production or (os.getenv("ENVIRONMENT", "").strip().lower() == "production"):
        raise RuntimeError("REFUSED: Demo seed script cannot run when ENVIRONMENT=production.")


async def seed_demo_data(reset: bool = False, demo_password: Optional[str] = None) -> dict:
    _guard_non_production()
    await init_system_db()
    pwd = demo_password or os.getenv("DEMO_SEED_PASSWORD", "DemoOpsPass123!")
    now = utc_now()

    async with AsyncSessionLocal() as db:
        if reset:
            ws_ids = [o["workspace_id"] for o in DEMO_ORGS]
            user_ids = [u["id"] for o in DEMO_ORGS for u in o["users"]]
            await db.execute(delete(IntegrationConnection).where(IntegrationConnection.workspace_id.in_(ws_ids)))
            await db.execute(delete(OrganizationDomain).where(OrganizationDomain.workspace_id.in_(ws_ids)))
            await db.execute(delete(WorkspaceMember).where(WorkspaceMember.workspace_id.in_(ws_ids)))
            await db.execute(delete(Workspace).where(Workspace.id.in_(ws_ids)))
            await db.execute(delete(User).where(User.id.in_(user_ids)))
            await db.commit()

        created_orgs = 0
        created_users = 0

        for org in DEMO_ORGS:
            ws = (await db.execute(select(Workspace).where(Workspace.id == org["workspace_id"]))).scalar_one_or_none()
            if not ws:
                ws = Workspace(
                    id=org["workspace_id"],
                    name=org["name"],
                    slug=org["slug"],
                    company_email=f"ops@{org['domain']}",
                    website=f"https://{org['domain']}",
                    industry="Cloud & DevOps",
                    official_domain=org["domain"],
                    verification_status="verified",
                    verified_at=now,
                    admin_authority_verified=True,
                    owner_user_id=org["users"][0]["id"],
                    status="active",
                    created_at=now,
                )
                db.add(ws)
                created_orgs += 1

            dom = (
                await db.execute(
                    select(OrganizationDomain).where(
                        OrganizationDomain.workspace_id == org["workspace_id"],
                        OrganizationDomain.domain == org["domain"],
                    )
                )
            ).scalar_one_or_none()
            if not dom:
                db.add(
                    OrganizationDomain(
                        id=f"dom-{org['workspace_id']}",
                        workspace_id=org["workspace_id"],
                        domain=org["domain"],
                        verification_status="verified",
                        verification_method="simulated",
                        verified_at=now,
                        created_at=now,
                    )
                )

            for u_spec in org["users"]:
                u = (await db.execute(select(User).where(User.email == u_spec["email"]))).scalar_one_or_none()
                if not u:
                    u = User(
                        id=u_spec["id"],
                        email=u_spec["email"],
                        hashed_password=hash_password(pwd),
                        full_name=u_spec["name"],
                        role=u_spec["role"],
                        is_active=True,
                        is_verified=True,
                        account_type="company" if u_spec["role"] == "admin" else "company_employee",
                        account_status="active",
                        company_name=org["name"],
                        created_at=now,
                    )
                    db.add(u)
                    created_users += 1

                mem = (
                    await db.execute(
                        select(WorkspaceMember).where(
                            WorkspaceMember.workspace_id == org["workspace_id"],
                            WorkspaceMember.user_id == u.id,
                        )
                    )
                ).scalar_one_or_none()
                if not mem:
                    db.add(
                        WorkspaceMember(
                            id=f"mem-{u_spec['id']}",
                            workspace_id=org["workspace_id"],
                            user_id=u.id,
                            role=u_spec["role"],
                            membership_status="active",
                            joined_at=now,
                        )
                    )

            for provider in ("postgresql", "github", "email", "calendar"):
                conn = (
                    await db.execute(
                        select(IntegrationConnection).where(
                            IntegrationConnection.workspace_id == org["workspace_id"],
                            IntegrationConnection.provider == provider,
                        )
                    )
                ).scalar_one_or_none()
                if not conn:
                    db.add(
                        IntegrationConnection(
                            id=f"conn-{org['workspace_id']}-{provider}",
                            workspace_id=org["workspace_id"],
                            provider=provider,
                            status="connected",
                            details_json=f'{{"name": "{org["name"]} {provider}"}}',
                        )
                    )

        await db.commit()
    return {"created_orgs": created_orgs, "created_users": created_users}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Seed synthetic OpsPilot demo organizations")
    parser.add_argument("--reset", action="store_true", help="Reset and recreate demo organizations")
    args = parser.parse_args()
    res = asyncio.run(seed_demo_data(reset=args.reset))
    print(f"Demo seed complete: {res}")
