"""
Authentication & RBAC Dependencies
Enforces strict JWT token validation, eliminates anonymous fallback,
and guarantees workspace authorization checks.
"""

from typing import Optional, List
from fastapi import Depends, HTTPException, Header, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.core.db import get_db
from app.core.security import decode_access_token
from app.models.models import User, Workspace, WorkspaceMember, RevokedToken
from app.core.permissions import has_permission, get_role_permissions, ROLE_ADMIN

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login", auto_error=False)

async def get_current_user(
    token: Optional[str] = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db)
) -> User:
    """
    Strictly verifies JWT Bearer token.
    Zero unauthenticated administrator fallback in ANY environment.
    """
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token required. Anonymous access is strictly prohibited."
        )

    payload = decode_access_token(token)
    if not payload or "sub" not in payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token"
        )

    stmt = select(User).where(User.id == payload["sub"])
    user = (await db.execute(stmt)).scalar_one_or_none()
    if not user or not user.is_active or getattr(user, "account_status", "active") != "active":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive"
        )

    # Verify token_version (invalidated on password reset) and jti revocation (logout)
    if payload.get("tv", 1) != (getattr(user, "token_version", 1) or 1):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session invalidated. Please sign in again."
        )

    jti = payload.get("jti")
    if jti:
        revoked = (await db.execute(select(RevokedToken).where(RevokedToken.jti == jti))).scalar_one_or_none()
        if revoked:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token has been revoked. Please sign in again."
            )

    return user

async def get_current_workspace_member(
    x_workspace_id: Optional[str] = Header(None, alias="X-Workspace-Id"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
) -> WorkspaceMember:
    """
    Validates workspace membership for the authenticated user.
    Prevents cross-tenant and cross-workspace access.
    """
    if x_workspace_id:
        target_workspace_id = x_workspace_id
    else:
        # Determine the user's registered workspace from their membership records
        user_mem_stmt = (
            select(WorkspaceMember)
            .where(WorkspaceMember.user_id == user.id)
            .order_by(WorkspaceMember.id.desc())
        )
        primary_mem = (await db.execute(user_mem_stmt)).scalars().first()
        target_workspace_id = primary_mem.workspace_id if primary_mem else "default-ops"
    
    # Check workspace existence
    ws_stmt = select(Workspace).where(Workspace.id == target_workspace_id)
    ws = (await db.execute(ws_stmt)).scalar_one_or_none()
    if not ws or getattr(ws, "status", "active") != "active":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workspace '{target_workspace_id}' not found or inactive."
        )

    # Check membership strictly (no hardcoded email cross-tenant bypass)
    mem_stmt = select(WorkspaceMember).where(
        WorkspaceMember.workspace_id == target_workspace_id,
        WorkspaceMember.user_id == user.id
    )
    membership = (await db.execute(mem_stmt)).scalar_one_or_none()
    
    if not membership:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied: You are not a member of workspace '{target_workspace_id}'."
        )

    if getattr(membership, "membership_status", "active") != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied: Your workspace membership is '{membership.membership_status}'."
        )

    return membership


async def get_verified_workspace_member(
    member: WorkspaceMember = Depends(get_current_workspace_member),
    db: AsyncSession = Depends(get_db)
) -> WorkspaceMember:
    """
    Ensures the active workspace is verified before permitting confidential integrations,
    AI operations, approvals, or employee invitations.
    """
    ws = (await db.execute(select(Workspace).where(Workspace.id == member.workspace_id))).scalar_one_or_none()
    if not ws or getattr(ws, "verification_status", "verified") != "verified":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization verification is pending. Complete domain ownership and authority verification before accessing operational resources."
        )
    return member

def require_role(allowed_roles: list[str]):
    async def role_checker(
        user: User = Depends(get_current_user),
        member: WorkspaceMember = Depends(get_current_workspace_member),
    ) -> User:
        if member.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Action requires one of the following roles: {allowed_roles}"
            )
        return user
    return role_checker

def require_permission(permission: str):
    """
    FastAPI dependency enforcing granular workspace-scoped permission authorization.
    Rejects unauthorized access with HTTP 403 Forbidden.
    """
    async def permission_checker(
        user: User = Depends(get_current_user),
        member: WorkspaceMember = Depends(get_current_workspace_member),
    ) -> User:
        if not has_permission(member.role, permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Action forbidden: Role '{member.role}' lacks required permission '{permission}'."
            )
        return user
    return permission_checker
