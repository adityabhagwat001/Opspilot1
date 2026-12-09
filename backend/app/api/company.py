"""
Company & Organization Management API Endpoints
Enforces Enterprise Administrator authorization for employee listing,
role promotion/demotion, member deactivation/removal, and invitation management.
Guarantees the sole remaining administrator cannot be removed or demoted.
"""

import os
import uuid
import secrets
import datetime
from typing import List, Dict, Any, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, update, delete
from app.core.db import get_db
from app.core.config import settings
from app.core.security import hash_token
from app.models.models import (
    User,
    Workspace,
    WorkspaceMember,
    WorkspaceInvitation,
    OrganizationDomain,
    AuthSession,
    ApprovalRequest,
    AuditLog,
    utc_now,
)
from app.schemas.schemas import (
    UpdateMemberRoleRequest,
    AddDomainRequest,
    VerifyDomainRequest,
    ManualVerifyOrgRequest,
    SuspendMemberRequest,
    TransferOwnershipRequest,
)
from app.services.dns_verification import (
    normalize_domain,
    generate_dns_challenge_token,
    verify_dns_txt_challenge,
    is_reserved_demo_domain,
)
from app.services.email_service import send_invitation_email
from app.auth.deps import get_current_user, require_role, get_current_workspace_member

router = APIRouter(prefix="/company", tags=["Company Management"])

@router.get("")
async def get_company_details(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin"])),
    member: WorkspaceMember = Depends(get_current_workspace_member)
):
    """Returns active company organization workspace profile and member count."""
    ws = (await db.execute(select(Workspace).where(Workspace.id == member.workspace_id))).scalar_one_or_none()
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found.")

    member_count = await db.scalar(
        select(func.count(WorkspaceMember.id)).where(WorkspaceMember.workspace_id == member.workspace_id)
    ) or 0

    pending_invites_count = await db.scalar(
        select(func.count(WorkspaceInvitation.id)).where(
            WorkspaceInvitation.workspace_id == member.workspace_id,
            WorkspaceInvitation.status == "pending"
        )
    ) or 0

    suspended_count = await db.scalar(
        select(func.count(WorkspaceMember.id)).where(
            WorkspaceMember.workspace_id == member.workspace_id,
            WorkspaceMember.membership_status != "active"
        )
    ) or 0

    return {
        "id": ws.id,
        "name": ws.name,
        "slug": ws.slug,
        "company_email": ws.company_email,
        "website": ws.website,
        "industry": ws.industry,
        "official_domain": getattr(ws, "official_domain", None),
        "verification_status": getattr(ws, "verification_status", "verified"),
        "verified_at": ws.verified_at.isoformat() + "Z" if getattr(ws, "verified_at", None) else None,
        "admin_authority_verified": getattr(ws, "admin_authority_verified", False),
        "owner_user_id": getattr(ws, "owner_user_id", None),
        "status": ws.status,
        "member_count": member_count,
        "suspended_count": suspended_count,
        "pending_invites_count": pending_invites_count,
        "created_at": ws.created_at.isoformat() + "Z" if ws.created_at else None
    }


@router.get("/members")
async def list_company_members(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin"])),
    member: WorkspaceMember = Depends(get_current_workspace_member)
):
    """Lists all active members enrolled in this company workspace."""
    stmt = (
        select(WorkspaceMember, User)
        .join(User, WorkspaceMember.user_id == User.id)
        .where(WorkspaceMember.workspace_id == member.workspace_id)
        .order_by(WorkspaceMember.role.asc(), User.full_name.asc())
    )
    results = (await db.execute(stmt)).all()

    return [
        {
            "member_id": mem.id,
            "user_id": u.id,
            "full_name": u.full_name,
            "email": u.email,
            "role": mem.role,
            "membership_status": getattr(mem, "membership_status", "active"),
            "account_type": getattr(u, "account_type", "individual"),
            "account_status": getattr(u, "account_status", "active"),
            "is_verified": u.is_verified,
            "mfa_enabled": getattr(u, "mfa_enabled", False),
            "joined_at": mem.joined_at.isoformat() + "Z" if getattr(mem, "joined_at", None) else None,
            "deactivated_at": mem.deactivated_at.isoformat() + "Z" if getattr(mem, "deactivated_at", None) else None,
            "deactivation_reason": getattr(mem, "deactivation_reason", None),
            "last_login_at": u.last_login_at.isoformat() + "Z" if u.last_login_at else None
        }
        for mem, u in results
    ]


@router.put("/members/{member_id}/role")
async def update_member_role(
    member_id: str,
    payload: UpdateMemberRoleRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin"])),
    member: WorkspaceMember = Depends(get_current_workspace_member)
):
    """
    Updates an employee's role within the organization.
    Guarantees that the sole administrator cannot be demoted.
    """
    if payload.role not in ("admin", "operator", "viewer"):
        raise HTTPException(status_code=400, detail="Role must be 'admin', 'operator', or 'viewer'.")

    target_mem = (await db.execute(
        select(WorkspaceMember).where(
            WorkspaceMember.id == member_id,
            WorkspaceMember.workspace_id == member.workspace_id
        )
    )).scalar_one_or_none()

    if not target_mem:
        raise HTTPException(status_code=404, detail="Workspace member not found.")

    # Guardrail: Sole administrator protection
    if target_mem.role == "admin" and payload.role != "admin":
        admin_count = await db.scalar(
            select(func.count(WorkspaceMember.id)).where(
                WorkspaceMember.workspace_id == member.workspace_id,
                WorkspaceMember.role == "admin"
            )
        ) or 0
        if admin_count <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Security protection: Cannot demote the sole remaining administrator of the organization."
            )

    target_mem.role = payload.role
    await db.commit()

    return {
        "status": "SUCCESS",
        "message": f"Member role updated to {payload.role}.",
        "member_id": target_mem.id,
        "new_role": target_mem.role
    }


@router.delete("/members/{member_id}")
async def remove_member(
    member_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin"])),
    member: WorkspaceMember = Depends(get_current_workspace_member)
):
    """
    Removes an employee from the organization workspace.
    Guarantees the sole administrator cannot be removed.
    """
    target_mem = (await db.execute(
        select(WorkspaceMember).where(
            WorkspaceMember.id == member_id,
            WorkspaceMember.workspace_id == member.workspace_id
        )
    )).scalar_one_or_none()

    if not target_mem:
        raise HTTPException(status_code=404, detail="Workspace member not found.")

    # Guardrail: Sole administrator protection
    if target_mem.role == "admin":
        admin_count = await db.scalar(
            select(func.count(WorkspaceMember.id)).where(
                WorkspaceMember.workspace_id == member.workspace_id,
                WorkspaceMember.role == "admin"
            )
        ) or 0
        if admin_count <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Security protection: Cannot remove the sole remaining administrator of the organization."
            )

    await db.delete(target_mem)
    await db.commit()

    return {
        "status": "SUCCESS",
        "message": "Employee successfully removed from the organization workspace."
    }


@router.get("/invitations")
async def list_pending_invitations(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin"])),
    member: WorkspaceMember = Depends(get_current_workspace_member)
):
    """Lists all pending invitations issued for this workspace."""
    stmt = (
        select(WorkspaceInvitation)
        .where(
            WorkspaceInvitation.workspace_id == member.workspace_id,
            WorkspaceInvitation.status == "pending"
        )
        .order_by(WorkspaceInvitation.created_at.desc())
    )
    invites = (await db.execute(stmt)).scalars().all()

    return [
        {
            "id": inv.id,
            "employee_name": getattr(inv, "employee_name", None),
            "email": inv.email,
            "role": inv.role,
            "hr_record_confirmed": getattr(inv, "hr_record_confirmed", False),
            "status": inv.status,
            "created_at": inv.created_at.isoformat() + "Z",
            "expires_at": inv.expires_at.isoformat() + "Z"
        }
        for inv in invites
    ]


@router.post("/invitations/{invitation_id}/resend")
async def resend_invitation(
    invitation_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin"])),
    member: WorkspaceMember = Depends(get_current_workspace_member)
):
    """Revokes the previous invitation token and issues a fresh 24-hour token."""
    inv = (await db.execute(
        select(WorkspaceInvitation).where(
            WorkspaceInvitation.id == invitation_id,
            WorkspaceInvitation.workspace_id == member.workspace_id
        )
    )).scalar_one_or_none()
    if not inv:
        raise HTTPException(status_code=404, detail="Invitation not found.")
    if inv.status == "accepted":
        raise HTTPException(status_code=400, detail="Cannot resend an already accepted invitation.")

    new_token = secrets.token_urlsafe(32)
    t_hash = hash_token(new_token)
    inv.token_hash = t_hash
    inv.invitation_token = f"sha256:{t_hash[:32]}"
    inv.status = "pending"
    inv.revoked_at = None
    inv.expires_at = utc_now() + datetime.timedelta(hours=settings.INVITATION_EXPIRE_HOURS)

    ws = (await db.execute(select(Workspace).where(Workspace.id == member.workspace_id))).scalar_one_or_none()
    db.add(AuditLog(
        user_id=user.id,
        workspace_id=member.workspace_id,
        action_type="INVITE_RESENT",
        target_system="iam",
        tool_name="resend_invitation",
        result_summary=f"Reissued invitation for {inv.email}",
        status="success",
    ))
    await db.commit()

    invite_url = send_invitation_email(
        to_email=inv.email,
        company_name=ws.name if ws else "OpsPilot Organization",
        inviter_name=user.full_name,
        invite_token=new_token
    )
    resp = {
        "status": "SUCCESS",
        "message": f"Invitation resent to {inv.email}.",
        "expires_at": inv.expires_at.isoformat() + "Z",
    }
    if os.getenv("PYTEST_CURRENT_TEST"):
        resp["invitation_token"] = new_token
        resp["invite_url"] = invite_url
    return resp


@router.delete("/invitations/{invitation_id}")
async def revoke_invitation(
    invitation_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin"])),
    member: WorkspaceMember = Depends(get_current_workspace_member)
):
    """Revokes a pending employee invitation."""
    inv = (await db.execute(
        select(WorkspaceInvitation).where(
            WorkspaceInvitation.id == invitation_id,
            WorkspaceInvitation.workspace_id == member.workspace_id
        )
    )).scalar_one_or_none()

    if not inv:
        raise HTTPException(status_code=404, detail="Invitation not found.")

    inv.status = "revoked"
    inv.revoked_at = utc_now()
    db.add(AuditLog(
        user_id=user.id,
        workspace_id=member.workspace_id,
        action_type="INVITE_REVOKED",
        target_system="iam",
        tool_name="revoke_invitation",
        result_summary=f"Revoked invitation for {inv.email}",
        status="success",
    ))
    await db.commit()

    return {
        "status": "SUCCESS",
        "message": f"Invitation to {inv.email} has been revoked."
    }


@router.post("/members/{member_id}/suspend")
async def suspend_or_deactivate_member(
    member_id: str,
    payload: SuspendMemberRequest = SuspendMemberRequest(),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin"])),
    member: WorkspaceMember = Depends(get_current_workspace_member)
):
    """
    Suspends/deactivates an employee's organization membership:
    - Immediately blocks workspace access
    - Revokes active AuthSessions in this workspace
    - Cancels pending ApprovalRequests from that user in this workspace
    - Preserves all historical AuditLog records
    - Protects the sole remaining active administrator
    """
    target_mem = (await db.execute(
        select(WorkspaceMember).where(
            WorkspaceMember.id == member_id,
            WorkspaceMember.workspace_id == member.workspace_id
        )
    )).scalar_one_or_none()
    if not target_mem:
        raise HTTPException(status_code=404, detail="Workspace member not found.")

    if target_mem.role == "admin" and getattr(target_mem, "membership_status", "active") == "active":
        active_admins = await db.scalar(
            select(func.count(WorkspaceMember.id)).where(
                WorkspaceMember.workspace_id == member.workspace_id,
                WorkspaceMember.role == "admin",
                WorkspaceMember.membership_status == "active"
            )
        ) or 0
        if active_admins <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Security protection: Cannot suspend or deactivate the sole remaining active administrator."
            )

    now = utc_now()
    target_mem.membership_status = "suspended"
    target_mem.deactivated_at = now
    target_mem.deactivated_by_user_id = user.id
    target_mem.deactivation_reason = payload.reason or "Suspended by organization administrator"

    # Revoke active sessions for this user in this workspace
    await db.execute(
        update(AuthSession)
        .where(
            AuthSession.user_id == target_mem.user_id,
            AuthSession.workspace_id == member.workspace_id,
            AuthSession.revoked_at.is_(None)
        )
        .values(revoked_at=now, revoked_reason="member_suspended")
    )

    # Cancel pending approval requests submitted by the deactivated user in this workspace
    await db.execute(
        update(ApprovalRequest)
        .where(
            ApprovalRequest.requesting_user_id == target_mem.user_id,
            ApprovalRequest.workspace_id == member.workspace_id,
            ApprovalRequest.approval_status == "pending"
        )
        .values(approval_status="rejected")
    )

    db.add(AuditLog(
        user_id=user.id,
        workspace_id=member.workspace_id,
        action_type="MEMBER_SUSPENDED",
        target_system="iam",
        tool_name="suspend_or_deactivate_member",
        result_summary=f"Suspended member {target_mem.user_id} (reason={target_mem.deactivation_reason})",
        status="success",
    ))
    await db.commit()
    return {
        "status": "SUCCESS",
        "message": "Employee membership suspended and active workspace sessions revoked.",
        "member_id": target_mem.id,
        "membership_status": target_mem.membership_status,
    }


@router.post("/members/{member_id}/reactivate")
async def reactivate_member(
    member_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin"])),
    member: WorkspaceMember = Depends(get_current_workspace_member)
):
    """Reactivates a suspended organization member."""
    target_mem = (await db.execute(
        select(WorkspaceMember).where(
            WorkspaceMember.id == member_id,
            WorkspaceMember.workspace_id == member.workspace_id
        )
    )).scalar_one_or_none()
    if not target_mem:
        raise HTTPException(status_code=404, detail="Workspace member not found.")

    target_mem.membership_status = "active"
    target_mem.deactivated_at = None
    target_mem.deactivated_by_user_id = None
    target_mem.deactivation_reason = None

    db.add(AuditLog(
        user_id=user.id,
        workspace_id=member.workspace_id,
        action_type="MEMBER_REACTIVATED",
        target_system="iam",
        tool_name="reactivate_member",
        result_summary=f"Reactivated member {target_mem.user_id}",
        status="success",
    ))
    await db.commit()
    return {
        "status": "SUCCESS",
        "message": "Employee membership reactivated.",
        "member_id": target_mem.id,
        "membership_status": "active",
    }


@router.post("/transfer-ownership")
async def transfer_organization_ownership(
    payload: TransferOwnershipRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin"])),
    member: WorkspaceMember = Depends(get_current_workspace_member)
):
    """Transfers organization ownership to another active member (promoting to admin if needed)."""
    target_mem = (await db.execute(
        select(WorkspaceMember).where(
            WorkspaceMember.id == payload.target_member_id,
            WorkspaceMember.workspace_id == member.workspace_id,
            WorkspaceMember.membership_status == "active"
        )
    )).scalar_one_or_none()
    if not target_mem:
        raise HTTPException(status_code=404, detail="Active target member not found in workspace.")

    ws = (await db.execute(select(Workspace).where(Workspace.id == member.workspace_id))).scalar_one_or_none()
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found.")

    target_mem.role = "admin"
    ws.owner_user_id = target_mem.user_id
    db.add(AuditLog(
        user_id=user.id,
        workspace_id=member.workspace_id,
        action_type="OWNERSHIP_TRANSFERRED",
        target_system="iam",
        tool_name="transfer_organization_ownership",
        result_summary=f"Transferred organization ownership to user {target_mem.user_id}",
        status="success",
    ))
    await db.commit()
    return {
        "status": "SUCCESS",
        "message": "Organization ownership transferred.",
        "new_owner_user_id": target_mem.user_id,
    }


@router.get("/verification")
async def get_organization_verification(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin"])),
    member: WorkspaceMember = Depends(get_current_workspace_member)
):
    """Returns organization verification status and DNS TXT domain challenges."""
    ws = (await db.execute(select(Workspace).where(Workspace.id == member.workspace_id))).scalar_one_or_none()
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    domains = (await db.execute(
        select(OrganizationDomain)
        .where(OrganizationDomain.workspace_id == member.workspace_id)
        .order_by(OrganizationDomain.created_at.asc())
    )).scalars().all()

    return {
        "workspace_id": ws.id,
        "verification_status": getattr(ws, "verification_status", "verified"),
        "verified_at": ws.verified_at.isoformat() + "Z" if getattr(ws, "verified_at", None) else None,
        "official_domain": getattr(ws, "official_domain", None),
        "admin_authority_verified": getattr(ws, "admin_authority_verified", False),
        "admin_email_verified": user.is_verified,
        "dns_provider": settings.effective_dns_provider,
        "domains": [
            {
                "id": d.id,
                "domain": d.domain,
                "verification_status": d.verification_status,
                "verification_method": d.verification_method,
                "dns_challenge_token": d.dns_challenge_token,
                "txt_record_host": f"_opspilot-verify.{d.domain}",
                "is_reserved_demo_domain": is_reserved_demo_domain(d.domain),
                "verified_at": d.verified_at.isoformat() + "Z" if d.verified_at else None,
            }
            for d in domains
        ],
    }


@router.post("/domains")
async def add_organization_domain(
    payload: AddDomainRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin"])),
    member: WorkspaceMember = Depends(get_current_workspace_member)
):
    """Registers an additional domain for DNS ownership verification."""
    domain = normalize_domain(payload.domain)
    if not domain:
        raise HTTPException(status_code=400, detail="Invalid domain format.")

    claimed = (await db.execute(
        select(OrganizationDomain).where(
            OrganizationDomain.domain == domain,
            OrganizationDomain.verification_status == "verified"
        )
    )).scalar_one_or_none()
    if claimed:
        raise HTTPException(status_code=400, detail=f"Domain '{domain}' is already verified by another organization.")

    existing_own = (await db.execute(
        select(OrganizationDomain).where(
            OrganizationDomain.workspace_id == member.workspace_id,
            OrganizationDomain.domain == domain
        )
    )).scalar_one_or_none()
    if existing_own:
        raise HTTPException(status_code=400, detail=f"Domain '{domain}' is already registered for this organization.")

    dom = OrganizationDomain(
        id=f"dom-{uuid.uuid4().hex[:12]}",
        workspace_id=member.workspace_id,
        domain=domain,
        verification_status="pending",
        verification_method="dns_txt",
        dns_challenge_token=generate_dns_challenge_token(),
        created_at=utc_now(),
    )
    db.add(dom)
    await db.commit()
    return {
        "status": "SUCCESS",
        "id": dom.id,
        "domain": dom.domain,
        "txt_record_host": f"_opspilot-verify.{dom.domain}",
        "dns_challenge_token": dom.dns_challenge_token,
    }


@router.post("/verification/dns-verify")
async def verify_organization_dns(
    payload: VerifyDomainRequest = VerifyDomainRequest(),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin"])),
    member: WorkspaceMember = Depends(get_current_workspace_member)
):
    """Verifies domain ownership via live DNS TXT record lookup."""
    if not user.is_verified:
        raise HTTPException(status_code=403, detail="Verify your official administrator email before completing organization DNS verification.")

    query = select(OrganizationDomain).where(OrganizationDomain.workspace_id == member.workspace_id)
    if payload.domain_id:
        query = query.where(OrganizationDomain.id == payload.domain_id)
    dom = (await db.execute(query)).scalars().first()
    if not dom:
        raise HTTPException(status_code=404, detail="No domain verification challenge found.")

    # Prevent claiming a domain already verified by another organization
    other_claimed = (await db.execute(
        select(OrganizationDomain).where(
            OrganizationDomain.domain == dom.domain,
            OrganizationDomain.verification_status == "verified",
            OrganizationDomain.workspace_id != member.workspace_id
        )
    )).scalar_one_or_none()
    if other_claimed:
        raise HTTPException(status_code=400, detail=f"Domain '{dom.domain}' is already verified by another organization.")

    ok = await verify_dns_txt_challenge(dom.domain, dom.dns_challenge_token or "")
    if not ok:
        raise HTTPException(
            status_code=400,
            detail=f"DNS TXT record '{dom.dns_challenge_token}' not found at '_opspilot-verify.{dom.domain}'."
        )

    now = utc_now()
    dom.verification_status = "verified"
    dom.verified_at = now

    ws = (await db.execute(select(Workspace).where(Workspace.id == member.workspace_id))).scalar_one_or_none()
    if ws:
        ws.verification_status = "verified"
        ws.verified_at = now
        ws.admin_authority_verified = True

    db.add(AuditLog(
        user_id=user.id,
        workspace_id=member.workspace_id,
        action_type="ORG_DOMAIN_VERIFIED",
        target_system="iam",
        tool_name="verify_organization_dns",
        result_summary=f"Verified domain '{dom.domain}' via DNS TXT",
        status="success",
    ))
    await db.commit()
    return {
        "status": "SUCCESS",
        "message": f"Domain '{dom.domain}' and organization verified via DNS TXT.",
        "verification_status": "verified",
    }


@router.post("/verification/manual-verify")
async def manual_verify_organization(
    payload: ManualVerifyOrgRequest = ManualVerifyOrgRequest(),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin"])),
    member: WorkspaceMember = Depends(get_current_workspace_member)
):
    """
    Authorized manual verification fallback when DNS TXT verification is unavailable.
    Requires verified administrator email and records audit justification.
    """
    if not user.is_verified:
        raise HTTPException(status_code=403, detail="Administrator email verification is required before manual verification.")

    ws = (await db.execute(select(Workspace).where(Workspace.id == member.workspace_id))).scalar_one_or_none()
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found.")

    now = utc_now()
    ws.verification_status = "verified"
    ws.verified_at = now
    ws.admin_authority_verified = True

    domains = (await db.execute(
        select(OrganizationDomain).where(OrganizationDomain.workspace_id == member.workspace_id)
    )).scalars().all()
    for d in domains:
        if d.verification_status == "pending":
            d.verification_status = "verified"
            d.verification_method = "manual"
            d.verified_at = now

    db.add(AuditLog(
        user_id=user.id,
        workspace_id=member.workspace_id,
        action_type="ORG_MANUALLY_VERIFIED",
        target_system="iam",
        tool_name="manual_verify_organization",
        result_summary=f"Manual verification completed (justification={payload.justification or 'admin attestation'})",
        status="success",
    ))
    await db.commit()
    return {
        "status": "SUCCESS",
        "message": "Organization verified via authorized manual verification.",
        "verification_status": "verified",
    }

