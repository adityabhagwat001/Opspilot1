"""
Authentication & Identity Management Endpoints
Enterprise registration (Individual & Company), verified credential authentication,
password reset lifecycle, employee invitations, and rate-limited brute-force protection.
"""

import os
import re
import json
import uuid
import secrets
import datetime
from typing import Optional, Dict, List, Any
from fastapi import APIRouter, Depends, HTTPException, status, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, update
from app.core.db import get_db
from app.core.config import settings
from app.core.security import (
    hash_password,
    verify_password,
    create_access_token,
    decode_access_token,
    hash_token,
    create_refresh_token,
    create_mfa_challenge_token,
    decode_mfa_challenge_token,
)
from app.core.encryption import encrypt_secret, decrypt_secret
from app.core.totp import (
    generate_totp_secret,
    get_totp_uri,
    verify_totp_code,
    generate_recovery_codes,
    hash_recovery_code,
)
from app.services.dns_verification import normalize_domain, generate_dns_challenge_token, is_reserved_demo_domain
from app.models.models import (
    User,
    Workspace,
    WorkspaceMember,
    WorkspaceInvitation,
    OrganizationDomain,
    IntegrationConnection,
    RevokedToken,
    AuthSession,
    AuditLog,
    utc_now
)
from app.schemas.schemas import (
    LoginRequest, 
    TokenResponse,
    RegisterIndividualRequest,
    RegisterCompanyRequest,
    VerifyEmailRequest,
    ResendVerificationRequest,
    ForgotPasswordRequest,
    ResetPasswordRequest,
    InviteEmployeeRequest,
    RegisterInviteRequest,
    SwitchWorkspaceRequest,
    MFAVerifySetupRequest,
    MFAChallengeVerifyRequest,
    RefreshTokenRequest,
)
from app.auth.deps import (
    get_current_user,
    require_role,
    get_current_workspace_member,
    get_verified_workspace_member,
    oauth2_scheme,
)
from app.core.permissions import get_role_permissions
from app.services.email_service import (
    send_verification_email,
    send_password_reset_email,
    send_invitation_email
)

router = APIRouter(prefix="/auth", tags=["Authentication"])

# In-memory sliding window for brute-force protection
FAILED_ATTEMPTS: Dict[str, List[datetime.datetime]] = {}
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_WINDOW_SECONDS = 300  # 5 minutes

def _is_test_mode() -> bool:
    """Only expose verification/reset tokens in API responses during automated pytest runs."""
    return bool(os.getenv("PYTEST_CURRENT_TEST"))

def to_utc(dt: Optional[datetime.datetime]) -> Optional[datetime.datetime]:
    """Ensures datetime comparisons are consistently timezone-aware (UTC)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.timezone.utc)
    return dt

def check_rate_limit(key: str):
    now = datetime.datetime.now(datetime.timezone.utc)
    attempts = FAILED_ATTEMPTS.get(key, [])
    # Keep only attempts in window
    attempts = [t for t in attempts if (now - t).total_seconds() < LOCKOUT_WINDOW_SECONDS]
    FAILED_ATTEMPTS[key] = attempts
    if len(attempts) >= MAX_FAILED_ATTEMPTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts. Please wait 5 minutes before trying again."
        )

def record_failed_attempt(key: str):
    now = datetime.datetime.now(datetime.timezone.utc)
    attempts = FAILED_ATTEMPTS.get(key, [])
    attempts.append(now)
    FAILED_ATTEMPTS[key] = attempts

def clear_failed_attempts(key: str):
    FAILED_ATTEMPTS.pop(key, None)


def _verify_user_mfa(user: User, totp_code: Optional[str], recovery_code: Optional[str]) -> bool:
    """Verifies either a 6-digit TOTP code or a single-use recovery code (consuming it if matched)."""
    if totp_code and user.mfa_secret_encrypted:
        secret = decrypt_secret(user.mfa_secret_encrypted)
        if verify_totp_code(secret, totp_code):
            return True
    if recovery_code and user.mfa_recovery_codes_json:
        try:
            hashes = json.loads(user.mfa_recovery_codes_json)
        except Exception:
            hashes = []
        target_hash = hash_recovery_code(recovery_code)
        if target_hash in hashes:
            hashes.remove(target_hash)
            user.mfa_recovery_codes_json = json.dumps(hashes)
            return True
    return False


async def _issue_session_tokens(
    db: AsyncSession,
    user: User,
    workspace_id: str,
    effective_role: str,
    request: Optional[Request] = None,
    mfa_verified: bool = False,
) -> Dict[str, Any]:
    raw_refresh = create_refresh_token()
    session_id = f"sess-{uuid.uuid4().hex[:12]}"
    auth_session = AuthSession(
        id=session_id,
        user_id=user.id,
        workspace_id=workspace_id,
        refresh_token_hash=hash_token(raw_refresh),
        mfa_verified=mfa_verified,
        user_agent=request.headers.get("user-agent", "")[:250] if request else None,
        ip_address=request.client.host if (request and request.client) else None,
        expires_at=utc_now() + datetime.timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
        created_at=utc_now(),
        last_used_at=utc_now(),
    )
    db.add(auth_session)

    ws = (await db.execute(select(Workspace).where(Workspace.id == workspace_id))).scalar_one_or_none()
    ws_ver_status = getattr(ws, "verification_status", "verified") if ws else "verified"

    token = create_access_token({
        "sub": user.id,
        "email": user.email,
        "role": effective_role,
        "workspace_id": workspace_id,
        "sid": session_id,
        "tv": getattr(user, "token_version", 1) or 1,
    })

    await db.commit()

    return {
        "access_token": token,
        "refresh_token": raw_refresh,
        "session_id": session_id,
        "token_type": "bearer",
        "mfa_required": False,
        "user": {
            "id": user.id,
            "email": user.email,
            "full_name": user.full_name,
            "role": effective_role,
            "account_type": getattr(user, "account_type", "individual"),
            "company_name": getattr(user, "company_name", None),
            "workspace_id": workspace_id,
            "workspace_verification_status": ws_ver_status,
            "is_verified": user.is_verified,
            "mfa_enabled": getattr(user, "mfa_enabled", False),
            "permissions": get_role_permissions(effective_role),
        },
    }


@router.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest, request: Request, db: AsyncSession = Depends(get_db)):
    """
    Authenticates a registered, verified user against stored password hash.
    Enforces normalized email lookup, active membership, optional/enforced MFA, and rate-limiting.
    """
    clean_email = payload.email.strip().lower()
    check_rate_limit(clean_email)

    stmt = select(User).where(func.lower(User.email) == clean_email)
    user = (await db.execute(stmt)).scalar_one_or_none()
    
    if not user or not verify_password(payload.password, user.hashed_password):
        record_failed_attempt(clean_email)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password."
        )

    if not user.is_active or (getattr(user, "account_status", "active") != "active"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is inactive or suspended. Please contact your system administrator."
        )

    # Check email verification status (exempt existing default seed accounts)
    if not user.is_verified and user.email not in ("admin@opspilot.internal", "operator@opspilot.internal"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your email address has not been verified yet. Please check your email or click Resend Verification."
        )

    # Discover primary active workspace membership
    mem_stmt = (
        select(WorkspaceMember)
        .where(WorkspaceMember.user_id == user.id)
        .order_by(WorkspaceMember.id.desc())
    )
    memberships = (await db.execute(mem_stmt)).scalars().all()
    active_mem = next((m for m in memberships if getattr(m, "membership_status", "active") == "active"), None)
    if memberships and not active_mem:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your organization membership has been suspended or deactivated."
        )

    workspace_id = active_mem.workspace_id if active_mem else "default-ops"
    effective_role = active_mem.role if active_mem else user.role

    # MFA verification check when user has MFA enrolled
    mfa_verified = False
    if getattr(user, "mfa_enabled", False):
        if not payload.totp_code and not payload.recovery_code:
            challenge_token = create_mfa_challenge_token(user.id, workspace_id)
            return {
                "access_token": "",
                "token_type": "bearer",
                "mfa_required": True,
                "mfa_challenge_token": challenge_token,
                "user": {
                    "id": user.id,
                    "email": user.email,
                    "full_name": user.full_name,
                    "role": effective_role,
                    "workspace_id": workspace_id,
                    "mfa_enabled": True,
                },
            }
        if not _verify_user_mfa(user, payload.totp_code, payload.recovery_code):
            record_failed_attempt(clean_email)
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid MFA code.")
        mfa_verified = True

    clear_failed_attempts(clean_email)
    user.last_login_at = utc_now()
    db.add(AuditLog(
        user_id=user.id,
        workspace_id=workspace_id,
        action_type="LOGIN_SUCCESS",
        target_system="iam",
        tool_name="login",
        result_summary=f"Authenticated session created (mfa_verified={mfa_verified})",
        status="success",
    ))

    return await _issue_session_tokens(db, user, workspace_id, effective_role, request=request, mfa_verified=mfa_verified)


@router.post("/register/individual")
async def register_individual(payload: RegisterIndividualRequest, db: AsyncSession = Depends(get_db)):
    """
    Unrestricted public employee/individual registration is disabled for enterprise security.
    Users must either register an organization or join via an administrator invitation.
    """
    if not settings.ALLOW_PUBLIC_INDIVIDUAL_REGISTRATION:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Public employee registration is disabled. Register your organization or accept an administrator invitation."
        )
    if len(payload.password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters long.")
    
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")

    clean_email = payload.email.strip().lower()
    existing_stmt = select(User).where(func.lower(User.email) == clean_email)
    existing_user = (await db.execute(existing_stmt)).scalar_one_or_none()
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An account with this email address already exists. Please sign in instead."
        )

    verification_token = secrets.token_urlsafe(32)
    new_user = User(
        id=f"usr-{uuid.uuid4().hex[:12]}",
        email=clean_email,
        hashed_password=hash_password(payload.password),
        full_name=payload.full_name.strip(),
        role="operator",
        is_active=True,
        is_verified=False,
        verification_token=hash_token(verification_token),
        verification_token_expires_at=utc_now() + datetime.timedelta(hours=24),
        account_type="individual",
        created_at=utc_now()
    )
    db.add(new_user)

    # Attach to default operational workspace
    db.add(WorkspaceMember(
        id=f"mem-{uuid.uuid4().hex[:12]}",
        workspace_id="default-ops",
        user_id=new_user.id,
        role="operator"
    ))
    await db.commit()

    # Dispatch verification email
    verify_url = send_verification_email(
        to_email=new_user.email,
        full_name=new_user.full_name,
        verification_token=verification_token
    )

    resp = {
        "status": "SUCCESS",
        "message": "Account created successfully. A verification link has been sent to your email address.",
        "user_id": new_user.id,
    }
    if _is_test_mode():
        resp["verification_token"] = verification_token
        resp["verification_url"] = verify_url
    return resp


@router.post("/register/company")
async def register_company(payload: RegisterCompanyRequest, db: AsyncSession = Depends(get_db)):
    """
    Registers a new Company Organization workspace and an Enterprise Administrator account.
    Creates isolated workspace, assigns admin privileges, and issues verification token.
    """
    if len(payload.password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters long.")

    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")

    clean_email = payload.admin_email.strip().lower()
    existing_stmt = select(User).where(func.lower(User.email) == clean_email)
    existing_user = (await db.execute(existing_stmt)).scalar_one_or_none()
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An account with this administrator email already exists. Please sign in instead."
        )

    # Extract and validate official company domain
    official_domain = normalize_domain(
        payload.official_domain or payload.company_website or payload.company_email or clean_email
    )
    if official_domain:
        claimed = (await db.execute(
            select(OrganizationDomain).where(
                OrganizationDomain.domain == official_domain,
                OrganizationDomain.verification_status == "verified"
            )
        )).scalar_one_or_none()
        if claimed:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Domain '{official_domain}' is already verified and claimed by another organization."
            )

    # Generate workspace slug from company name
    raw_slug = re.sub(r'[^a-z0-9]+', '-', payload.company_name.lower()).strip('-') or "company-ops"
    slug_stmt = select(Workspace).where(Workspace.slug == raw_slug)
    if (await db.execute(slug_stmt)).scalar_one_or_none():
        raw_slug = f"{raw_slug}-{uuid.uuid4().hex[:6]}"

    workspace_id = f"ws-{uuid.uuid4().hex[:10]}"
    verification_token = secrets.token_urlsafe(32)
    admin_user_id = f"usr-{uuid.uuid4().hex[:12]}"

    company_ws = Workspace(
        id=workspace_id,
        name=payload.company_name.strip(),
        slug=raw_slug,
        company_email=payload.company_email.strip().lower() if payload.company_email else clean_email,
        website=payload.company_website.strip() if payload.company_website else None,
        industry=payload.industry.strip() if payload.industry else None,
        official_domain=official_domain,
        verification_status="pending",
        admin_authority_verified=bool(payload.admin_authority_confirmed),
        owner_user_id=admin_user_id,
        status="active",
        created_at=utc_now()
    )
    db.add(company_ws)

    dns_challenge = generate_dns_challenge_token()
    if official_domain:
        db.add(OrganizationDomain(
            id=f"dom-{uuid.uuid4().hex[:12]}",
            workspace_id=company_ws.id,
            domain=official_domain,
            verification_status="pending",
            verification_method="dns_txt",
            dns_challenge_token=dns_challenge,
            created_at=utc_now(),
        ))

    admin_user = User(
        id=admin_user_id,
        email=clean_email,
        hashed_password=hash_password(payload.password),
        full_name=payload.admin_full_name.strip(),
        role="admin",
        is_active=True,
        is_verified=False,
        verification_token=hash_token(verification_token),
        verification_token_expires_at=utc_now() + datetime.timedelta(hours=24),
        account_type="company",
        account_status="active",
        company_name=payload.company_name.strip(),
        created_at=utc_now()
    )
    db.add(admin_user)

    # Associate registering administrator with the company workspace
    db.add(WorkspaceMember(
        id=f"mem-{uuid.uuid4().hex[:12]}",
        workspace_id=company_ws.id,
        user_id=admin_user.id,
        role="admin",
        membership_status="active",
        joined_at=utc_now(),
    ))

    db.add(AuditLog(
        user_id=admin_user.id,
        workspace_id=company_ws.id,
        action_type="ORG_REGISTERED",
        target_system="iam",
        tool_name="register_company",
        result_summary=f"Organization '{company_ws.name}' registered (domain={official_domain}, status=pending)",
        status="success",
    ))

    # Seed isolated integration connections for this workspace
    for provider, name in [
        ("postgresql", f"{payload.company_name} PostgreSQL Operations DB"),
        ("github", f"{payload.company_name} GitHub Enterprise Integration"),
        ("email", f"{payload.company_name} Operational Mail Integration"),
        ("calendar", f"{payload.company_name} Engineering Calendar")
    ]:
        db.add(IntegrationConnection(
            id=f"conn-{uuid.uuid4().hex[:12]}",
            workspace_id=company_ws.id,
            provider=provider,
            status="connected",
            details_json=json.dumps({"name": name})
        ))

    try:
        await db.commit()
    except Exception as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Transactional failure during company registration: {str(exc)}"
        )

    # Dispatch verification email
    verify_url = send_verification_email(
        to_email=admin_user.email,
        full_name=admin_user.full_name,
        verification_token=verification_token
    )

    resp = {
        "status": "SUCCESS",
        "message": "Company workspace and administrator account registered. Complete email and domain verification to activate.",
        "workspace_id": company_ws.id,
        "admin_user_id": admin_user.id,
        "official_domain": official_domain,
        "is_reserved_demo_domain": is_reserved_demo_domain(official_domain),
        "verification_status": "pending",
        "dns_challenge_token": dns_challenge if official_domain else None,
    }
    if _is_test_mode():
        resp["verification_token"] = verification_token
        resp["verification_url"] = verify_url
    return resp


@router.get("/verify-email")
async def verify_email_get(token: str = Query(...), db: AsyncSession = Depends(get_db)):
    """GET handler for email verification via browser link."""
    return await _process_email_verification(token, db)


@router.post("/verify-email")
async def verify_email_post(payload: VerifyEmailRequest, db: AsyncSession = Depends(get_db)):
    """POST handler for email verification via API."""
    return await _process_email_verification(payload.token, db)


async def _process_email_verification(token: str, db: AsyncSession):
    if not token or not token.strip():
        raise HTTPException(status_code=400, detail="Missing email verification token.")

    token_digest = hash_token(token)
    stmt = select(User).where(
        (User.verification_token == token_digest) | (User.verification_token == token.strip())
    )
    user = (await db.execute(stmt)).scalar_one_or_none()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired email verification link."
        )

    if user.verification_token_expires_at and to_utc(user.verification_token_expires_at) < utc_now():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This verification link has expired. Please request a new verification email."
        )

    user.is_verified = True
    user.verification_token = None
    user.verification_token_expires_at = None
    await db.commit()

    return {
        "status": "SUCCESS",
        "message": "Your email address has been successfully verified! You can now sign in to OpsPilot."
    }


@router.post("/resend-verification")
async def resend_verification(payload: ResendVerificationRequest, db: AsyncSession = Depends(get_db)):
    """Resends a new verification token for an unverified account."""
    clean_email = payload.email.strip().lower()
    stmt = select(User).where(func.lower(User.email) == clean_email)
    user = (await db.execute(stmt)).scalar_one_or_none()

    verify_url = None
    if user and not user.is_verified:
        new_token = secrets.token_urlsafe(32)
        user.verification_token = hash_token(new_token)
        user.verification_token_expires_at = utc_now() + datetime.timedelta(hours=24)
        await db.commit()
        verify_url = send_verification_email(user.email, user.full_name, new_token)

    resp = {
        "status": "SUCCESS",
        "message": "If an unverified account exists for this email address, a new verification link has been sent."
    }
    if _is_test_mode() and verify_url:
        resp["verification_url"] = verify_url
    return resp


@router.post("/forgot-password")
async def forgot_password(payload: ForgotPasswordRequest, db: AsyncSession = Depends(get_db)):
    """
    Initiates password recovery. Dispatches secure reset token without exposing user existence.
    """
    clean_email = payload.email.strip().lower()
    stmt = select(User).where(func.lower(User.email) == clean_email)
    user = (await db.execute(stmt)).scalar_one_or_none()

    reset_url = None
    if user and user.is_active:
        reset_token = secrets.token_urlsafe(32)
        user.reset_password_token = hash_token(reset_token)
        user.reset_password_token_expires_at = utc_now() + datetime.timedelta(minutes=30)
        await db.commit()
        reset_url = send_password_reset_email(user.email, user.full_name, reset_token)

    resp = {
        "status": "SUCCESS",
        "message": "If that email address is in our database, we have sent instructions to reset your password.",
    }
    if _is_test_mode() and reset_url:
        resp["reset_url"] = reset_url
    return resp


@router.post("/reset-password")
async def reset_password(payload: ResetPasswordRequest, db: AsyncSession = Depends(get_db)):
    """
    Validates password reset token and securely updates stored password hash.
    """
    if len(payload.new_password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters long.")

    if payload.new_password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")

    reset_digest = hash_token(payload.token)
    stmt = select(User).where(
        (User.reset_password_token == reset_digest) | (User.reset_password_token == payload.token.strip())
    )
    user = (await db.execute(stmt)).scalar_one_or_none()

    if not user:
        raise HTTPException(status_code=400, detail="Invalid or expired password reset link.")

    if user.reset_password_token_expires_at and to_utc(user.reset_password_token_expires_at) < utc_now():
        raise HTTPException(status_code=400, detail="Password reset link has expired. Please request a new one.")

    user.hashed_password = hash_password(payload.new_password)
    user.reset_password_token = None
    user.reset_password_token_expires_at = None
    user.token_version = (getattr(user, "token_version", 1) or 1) + 1
    await db.commit()

    return {
        "status": "SUCCESS",
        "message": "Your password has been successfully reset. You may now sign in with your new credentials."
    }


@router.post("/invite")
async def invite_employee(
    payload: InviteEmployeeRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin"])),
    member: WorkspaceMember = Depends(get_verified_workspace_member)
):
    """
    Allows an Administrator of a verified organization to invite an employee.
    Enforces allowed roles, verified domain matching, duplicate prevention, and hashed token storage.
    """
    clean_email = payload.email.strip().lower()
    assigned_role = (payload.role or "operator").strip().lower()
    if assigned_role not in ("admin", "operator", "viewer"):
        raise HTTPException(status_code=400, detail="Role must be 'admin', 'operator', or 'viewer'.")

    # Validate email domain against verified organization domains (when configured)
    verified_domains = (await db.execute(
        select(OrganizationDomain.domain).where(
            OrganizationDomain.workspace_id == member.workspace_id,
            OrganizationDomain.verification_status == "verified"
        )
    )).scalars().all()
    if verified_domains:
        email_domain = normalize_domain(clean_email)
        if not email_domain or email_domain not in verified_domains:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Employee email domain must match one of the organization's verified domains: {', '.join(verified_domains)}."
            )

    # Check if already a member of this workspace
    user_stmt = select(User).where(func.lower(User.email) == clean_email)
    existing_user = (await db.execute(user_stmt)).scalar_one_or_none()
    if existing_user:
        mem_stmt = select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == member.workspace_id,
            WorkspaceMember.user_id == existing_user.id,
            WorkspaceMember.membership_status == "active"
        )
        if (await db.execute(mem_stmt)).scalar_one_or_none():
            raise HTTPException(status_code=400, detail="This user is already an active member of this workspace.")

    # Prevent duplicate pending invitations for the same email in this workspace
    dup_inv = (await db.execute(
        select(WorkspaceInvitation).where(
            WorkspaceInvitation.workspace_id == member.workspace_id,
            func.lower(WorkspaceInvitation.email) == clean_email,
            WorkspaceInvitation.status == "pending"
        )
    )).scalar_one_or_none()
    if dup_inv and to_utc(dup_inv.expires_at) > utc_now():
        raise HTTPException(status_code=400, detail="An active pending invitation already exists for this email address.")

    ws_stmt = select(Workspace).where(Workspace.id == member.workspace_id)
    ws = (await db.execute(ws_stmt)).scalar_one_or_none()
    company_name = ws.name if ws else "OpsPilot Organization"

    invite_token = secrets.token_urlsafe(32)
    t_hash = hash_token(invite_token)
    invitation = WorkspaceInvitation(
        id=f"inv-{uuid.uuid4().hex[:12]}",
        workspace_id=member.workspace_id,
        employee_name=payload.employee_name.strip() if payload.employee_name else None,
        email=clean_email,
        role=assigned_role,
        invitation_token=f"sha256:{t_hash[:32]}",
        token_hash=t_hash,
        invited_by_user_id=user.id,
        hr_record_confirmed=bool(payload.hr_record_confirmed),
        status="pending",
        created_at=utc_now(),
        expires_at=utc_now() + datetime.timedelta(hours=settings.INVITATION_EXPIRE_HOURS)
    )
    db.add(invitation)
    db.add(AuditLog(
        user_id=user.id,
        workspace_id=member.workspace_id,
        action_type="INVITE_CREATED",
        target_system="iam",
        tool_name="invite_employee",
        result_summary=f"Invited {clean_email} as '{assigned_role}' (hr_confirmed={bool(payload.hr_record_confirmed)})",
        status="success",
    ))
    await db.commit()

    invite_url = send_invitation_email(
        to_email=clean_email,
        company_name=company_name,
        inviter_name=user.full_name,
        invite_token=invite_token
    )

    resp = {
        "status": "SUCCESS",
        "message": f"Invitation sent to {clean_email}.",
        "invitation_id": invitation.id,
        "expires_at": invitation.expires_at.isoformat() + "Z",
    }
    if _is_test_mode():
        resp["invitation_token"] = invite_token
        resp["invite_url"] = invite_url
    return resp


@router.get("/invite/validate")
async def validate_invitation_link(token: str = Query(...), db: AsyncSession = Depends(get_db)):
    """
    Read-only invitation validation (safe against email link scanners).
    Never consumes or mutates the invitation token.
    """
    t_hash = hash_token(token.strip())
    inv = (await db.execute(
        select(WorkspaceInvitation).where(WorkspaceInvitation.token_hash == t_hash)
    )).scalar_one_or_none()
    if not inv:
        raise HTTPException(status_code=404, detail="Invalid invitation token.")
    if inv.status == "revoked":
        raise HTTPException(status_code=400, detail="This invitation has been revoked.")
    if inv.status == "accepted":
        raise HTTPException(status_code=400, detail="This invitation has already been accepted.")
    if inv.status == "expired" or (to_utc(inv.expires_at) < utc_now()):
        raise HTTPException(status_code=400, detail="This invitation has expired.")

    ws = (await db.execute(select(Workspace).where(Workspace.id == inv.workspace_id))).scalar_one_or_none()
    existing_user = (await db.execute(select(User).where(func.lower(User.email) == inv.email.lower()))).scalar_one_or_none()

    return {
        "valid": True,
        "invitation_id": inv.id,
        "organization_name": ws.name if ws else "OpsPilot Organization",
        "organization_id": inv.workspace_id,
        "invited_email": inv.email,
        "employee_name": inv.employee_name,
        "assigned_role": inv.role,
        "expires_at": inv.expires_at.isoformat() + "Z",
        "existing_user": bool(existing_user),
    }


@router.post("/register-invite")
async def register_invited_employee(payload: RegisterInviteRequest, db: AsyncSession = Depends(get_db)):
    """
    Completes registration for an employee joining via an organization invitation token.
    Uses atomic status claim to prevent concurrent acceptance / replay.
    """
    if len(payload.password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters long.")

    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")

    raw_input = payload.token.strip()
    t_hash = hash_token(raw_input)

    stmt = select(WorkspaceInvitation).where(
        (WorkspaceInvitation.token_hash == t_hash) | (WorkspaceInvitation.invitation_token == raw_input),
        WorkspaceInvitation.status == "pending"
    )
    invitation = (await db.execute(stmt)).scalar_one_or_none()
    if not invitation:
        raise HTTPException(status_code=400, detail="Invalid, expired, or already used invitation token.")

    if to_utc(invitation.expires_at) < utc_now():
        invitation.status = "expired"
        await db.commit()
        raise HTTPException(status_code=400, detail="This invitation has expired.")

    # Atomically claim the pending invitation to prevent concurrent acceptance
    claim_res = await db.execute(
        update(WorkspaceInvitation)
        .where(
            WorkspaceInvitation.id == invitation.id,
            WorkspaceInvitation.status == "pending"
        )
        .values(status="accepted", accepted_at=utc_now())
    )
    if claim_res.rowcount == 0:
        raise HTTPException(status_code=400, detail="This invitation has already been accepted or revoked.")

    # Check if user account already exists for this email
    user_stmt = select(User).where(func.lower(User.email) == invitation.email.lower())
    user = (await db.execute(user_stmt)).scalar_one_or_none()
    if not user:
        user = User(
            id=f"usr-{uuid.uuid4().hex[:12]}",
            email=invitation.email.lower(),
            hashed_password=hash_password(payload.password),
            full_name=payload.full_name.strip(),
            role=invitation.role,
            is_active=True,
            is_verified=True,  # Verified via invitation link
            account_type="company_employee",
            created_at=utc_now()
        )
        db.add(user)
    else:
        if not verify_password(payload.password, user.hashed_password):
            await db.rollback()
            raise HTTPException(
                status_code=400,
                detail="An account already exists for this email. Please enter your existing account password to accept the invitation."
            )
        existing_mem = (await db.execute(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == invitation.workspace_id,
                WorkspaceMember.user_id == user.id
            )
        )).scalar_one_or_none()
        if existing_mem:
            if getattr(existing_mem, "membership_status", "active") == "active":
                await db.rollback()
                raise HTTPException(status_code=400, detail="User is already an active member of this organization workspace.")
            existing_mem.membership_status = "active"
            existing_mem.role = invitation.role
            existing_mem.deactivated_at = None
            existing_mem.deactivated_by_user_id = None
            existing_mem.deactivation_reason = None
        else:
            db.add(WorkspaceMember(
                id=f"mem-{uuid.uuid4().hex[:12]}",
                workspace_id=invitation.workspace_id,
                user_id=user.id,
                role=invitation.role,
                membership_status="active",
                invited_by_user_id=invitation.invited_by_user_id,
                joined_at=utc_now(),
            ))

    if not any(isinstance(obj, WorkspaceMember) for obj in db.new) and user.id not in [
        getattr(obj, "user_id", None) for obj in db.dirty if isinstance(obj, WorkspaceMember)
    ]:
        db.add(WorkspaceMember(
            id=f"mem-{uuid.uuid4().hex[:12]}",
            workspace_id=invitation.workspace_id,
            user_id=user.id,
            role=invitation.role,
            membership_status="active",
            invited_by_user_id=invitation.invited_by_user_id,
            joined_at=utc_now(),
        ))

    db.add(AuditLog(
        user_id=user.id,
        workspace_id=invitation.workspace_id,
        action_type="INVITE_ACCEPTED",
        target_system="iam",
        tool_name="register_invited_employee",
        result_summary=f"Employee {invitation.email} joined workspace with role '{invitation.role}'",
        status="success",
    ))
    await db.commit()

    return {
        "status": "SUCCESS",
        "message": "Account activated and linked to the organization workspace! You may now sign in."
    }


@router.get("/workspaces")
async def list_user_workspaces(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Lists all organization workspaces where the user holds active membership."""
    stmt = (
        select(Workspace, WorkspaceMember.role)
        .join(WorkspaceMember, Workspace.id == WorkspaceMember.workspace_id)
        .where(
            WorkspaceMember.user_id == user.id,
            WorkspaceMember.membership_status == "active"
        )
    )
    res = await db.execute(stmt)
    rows = res.all()
    return [
        {
            "id": ws.id,
            "name": ws.name,
            "slug": ws.slug,
            "company_email": ws.company_email,
            "website": ws.website,
            "industry": ws.industry,
            "role": role,
            "status": ws.status
        }
        for ws, role in rows
    ]


@router.post("/switch-workspace")
async def switch_workspace(
    payload: SwitchWorkspaceRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    Switches active workspace context and issues an updated JWT token with the new tenant scope.
    """
    mem_stmt = select(WorkspaceMember).where(
        WorkspaceMember.workspace_id == payload.workspace_id,
        WorkspaceMember.user_id == user.id,
        WorkspaceMember.membership_status == "active"
    )
    membership = (await db.execute(mem_stmt)).scalar_one_or_none()
    if not membership:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You do not have an active membership in this workspace."
        )

    ws_stmt = select(Workspace).where(Workspace.id == payload.workspace_id)
    ws = (await db.execute(ws_stmt)).scalar_one_or_none()
    if not ws or ws.status != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The requested workspace is not currently active."
        )

    token = create_access_token({
        "sub": user.id,
        "email": user.email,
        "role": membership.role,
        "workspace_id": ws.id,
        "tv": getattr(user, "token_version", 1) or 1,
    })

    return {
        "access_token": token,
        "token_type": "bearer",
        "workspace": {
            "id": ws.id,
            "name": ws.name,
            "role": membership.role
        }
    }


@router.post("/logout")
async def logout(
    token: Optional[str] = Depends(oauth2_scheme),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Revokes the current JWT access token and its associated AuthSession."""
    payload = decode_access_token(token) if token else None
    if payload and payload.get("jti"):
        jti = payload["jti"]
        exp_ts = payload.get("exp")
        expires_at = (
            datetime.datetime.fromtimestamp(exp_ts, tz=datetime.timezone.utc)
            if exp_ts else utc_now() + datetime.timedelta(hours=24)
        )
        existing = (await db.execute(select(RevokedToken).where(RevokedToken.jti == jti))).scalar_one_or_none()
        if not existing:
            db.add(RevokedToken(jti=jti, user_id=user.id, expires_at=expires_at))
    if payload and payload.get("sid"):
        await db.execute(
            update(AuthSession)
            .where(AuthSession.id == payload["sid"], AuthSession.user_id == user.id)
            .values(revoked_at=utc_now(), revoked_reason="user_logout")
        )
    await db.commit()
    return {"status": "SUCCESS", "message": "Signed out and session token revoked."}


@router.get("/me")
async def get_me(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """
    Returns current authenticated user identity, primary active workspace, and granular permissions.
    """
    mem_stmt = (
        select(WorkspaceMember)
        .where(
            WorkspaceMember.user_id == user.id,
            WorkspaceMember.membership_status == "active"
        )
        .order_by(WorkspaceMember.id.desc())
    )
    mem = (await db.execute(mem_stmt)).scalars().first()
    workspace_id = mem.workspace_id if mem else "default-ops"
    effective_role = mem.role if mem else user.role
    ws = (await db.execute(select(Workspace).where(Workspace.id == workspace_id))).scalar_one_or_none()

    return {
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
        "role": effective_role,
        "account_type": getattr(user, "account_type", "individual"),
        "company_name": getattr(user, "company_name", None),
        "workspace_id": workspace_id,
        "workspace_verification_status": getattr(ws, "verification_status", "verified") if ws else "verified",
        "is_verified": user.is_verified,
        "mfa_enabled": getattr(user, "mfa_enabled", False),
        "permissions": get_role_permissions(effective_role)
    }


@router.post("/mfa/enroll")
async def enroll_mfa(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Generates and stores an encrypted TOTP secret for MFA enrollment."""
    secret = generate_totp_secret()
    user.mfa_secret_encrypted = encrypt_secret(secret)
    await db.commit()
    return {
        "status": "SUCCESS",
        "secret": secret,
        "otpauth_uri": get_totp_uri(secret, user.email),
    }


@router.post("/mfa/verify-setup")
async def verify_mfa_setup(
    payload: MFAVerifySetupRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Confirms TOTP enrollment, enables MFA, and returns single-use recovery codes once."""
    if not user.mfa_secret_encrypted:
        raise HTTPException(status_code=400, detail="MFA enrollment has not been initiated.")
    secret = decrypt_secret(user.mfa_secret_encrypted)
    if not verify_totp_code(secret, payload.code):
        raise HTTPException(status_code=400, detail="Invalid 6-digit authenticator code.")

    plain_codes, hashed_codes = generate_recovery_codes()
    user.mfa_enabled = True
    user.mfa_recovery_codes_json = json.dumps(hashed_codes)
    db.add(AuditLog(
        user_id=user.id,
        workspace_id="default-ops",
        action_type="MFA_ENABLED",
        target_system="iam",
        tool_name="verify_mfa_setup",
        result_summary="User enabled TOTP MFA",
        status="success",
    ))
    await db.commit()
    return {
        "status": "SUCCESS",
        "message": "Multi-factor authentication enabled.",
        "recovery_codes": plain_codes,
    }


@router.post("/mfa/challenge", response_model=TokenResponse)
async def verify_mfa_challenge(
    payload: MFAChallengeVerifyRequest,
    request: Request,
    db: AsyncSession = Depends(get_db)
):
    """Completes login after MFA challenge verification and issues session tokens."""
    claims = decode_mfa_challenge_token(payload.mfa_challenge_token)
    if not claims:
        raise HTTPException(status_code=401, detail="Invalid or expired MFA challenge token.")

    user = (await db.execute(select(User).where(User.id == claims["sub"]))).scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="User not found or inactive.")
    if not _verify_user_mfa(user, payload.totp_code, payload.recovery_code):
        raise HTTPException(status_code=401, detail="Invalid MFA or recovery code.")

    ws_id = claims.get("ws", "default-ops")
    mem = (await db.execute(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == ws_id,
            WorkspaceMember.user_id == user.id,
            WorkspaceMember.membership_status == "active"
        )
    )).scalar_one_or_none()
    effective_role = mem.role if mem else user.role
    clear_failed_attempts(user.email.lower())
    user.last_login_at = utc_now()
    return await _issue_session_tokens(db, user, ws_id, effective_role, request=request, mfa_verified=True)


@router.post("/mfa/disable")
async def disable_mfa(
    payload: MFAVerifySetupRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Disables MFA after verifying a valid TOTP code."""
    if not getattr(user, "mfa_enabled", False) or not user.mfa_secret_encrypted:
        raise HTTPException(status_code=400, detail="MFA is not currently enabled.")
    secret = decrypt_secret(user.mfa_secret_encrypted)
    if not verify_totp_code(secret, payload.code):
        raise HTTPException(status_code=401, detail="Invalid 6-digit authenticator code.")
    user.mfa_enabled = False
    user.mfa_secret_encrypted = None
    user.mfa_recovery_codes_json = None
    await db.commit()
    return {"status": "SUCCESS", "message": "Multi-factor authentication disabled."}


@router.post("/refresh")
async def refresh_access_token(
    payload: RefreshTokenRequest,
    request: Request,
    db: AsyncSession = Depends(get_db)
):
    """
    Rotates refresh tokens with reuse detection.
    If a previously revoked refresh token is replayed, all user sessions in that workspace are revoked.
    """
    r_hash = hash_token(payload.refresh_token)
    sess = (await db.execute(select(AuthSession).where(AuthSession.refresh_token_hash == r_hash))).scalar_one_or_none()
    if not sess:
        raise HTTPException(status_code=401, detail="Invalid refresh token.")

    if sess.revoked_at is not None:
        # Refresh-token reuse detected: revoke all sessions for this user in this workspace
        await db.execute(
            update(AuthSession)
            .where(
                AuthSession.user_id == sess.user_id,
                AuthSession.workspace_id == sess.workspace_id,
                AuthSession.revoked_at.is_(None),
            )
            .values(revoked_at=utc_now(), revoked_reason="refresh_token_reuse_detected")
        )
        db.add(AuditLog(
            user_id=sess.user_id,
            workspace_id=sess.workspace_id,
            action_type="REFRESH_TOKEN_REUSE_DETECTED",
            target_system="iam",
            tool_name="refresh_access_token",
            result_summary="Revoked all active sessions after refresh token reuse",
            status="failure",
        ))
        await db.commit()
        raise HTTPException(status_code=401, detail="Refresh token reuse detected. All sessions revoked.")

    if to_utc(sess.expires_at) < utc_now():
        sess.revoked_at = utc_now()
        sess.revoked_reason = "expired"
        await db.commit()
        raise HTTPException(status_code=401, detail="Session expired. Please sign in again.")

    user = (await db.execute(select(User).where(User.id == sess.user_id))).scalar_one_or_none()
    mem = (await db.execute(
        select(WorkspaceMember).where(
            WorkspaceMember.user_id == sess.user_id,
            WorkspaceMember.workspace_id == sess.workspace_id,
            WorkspaceMember.membership_status == "active",
        )
    )).scalar_one_or_none()
    if not user or not user.is_active or not mem:
        sess.revoked_at = utc_now()
        sess.revoked_reason = "membership_or_user_inactive"
        await db.commit()
        raise HTTPException(status_code=403, detail="Session is no longer authorized.")

    new_refresh = create_refresh_token()
    now = utc_now()
    sess.revoked_at = now
    sess.revoked_reason = "rotated"
    sess.last_used_at = now

    new_sess_id = f"sess-{uuid.uuid4().hex[:12]}"
    db.add(AuthSession(
        id=new_sess_id,
        user_id=user.id,
        workspace_id=sess.workspace_id,
        refresh_token_hash=hash_token(new_refresh),
        mfa_verified=sess.mfa_verified,
        user_agent=request.headers.get("user-agent", "")[:250] if request else sess.user_agent,
        ip_address=request.client.host if (request and request.client) else sess.ip_address,
        expires_at=now + datetime.timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
        created_at=now,
        last_used_at=now,
    ))
    access_token = create_access_token({
        "sub": user.id,
        "email": user.email,
        "role": mem.role,
        "workspace_id": sess.workspace_id,
        "sid": new_sess_id,
        "tv": getattr(user, "token_version", 1) or 1,
    })
    await db.commit()
    return {
        "access_token": access_token,
        "refresh_token": new_refresh,
        "session_id": new_sess_id,
        "token_type": "bearer",
    }


@router.get("/sessions")
async def list_my_sessions(
    user: User = Depends(get_current_user),
    member: WorkspaceMember = Depends(get_current_workspace_member),
    db: AsyncSession = Depends(get_db)
):
    """Lists active and recent sessions for the authenticated user in their workspace."""
    rows = (await db.execute(
        select(AuthSession)
        .where(AuthSession.user_id == user.id, AuthSession.workspace_id == member.workspace_id)
        .order_by(AuthSession.created_at.desc())
        .limit(20)
    )).scalars().all()
    return [
        {
            "id": s.id,
            "workspace_id": s.workspace_id,
            "mfa_verified": s.mfa_verified,
            "user_agent": s.user_agent,
            "ip_address": s.ip_address,
            "created_at": s.created_at.isoformat() + "Z" if s.created_at else None,
            "last_used_at": s.last_used_at.isoformat() + "Z" if s.last_used_at else None,
            "expires_at": s.expires_at.isoformat() + "Z" if s.expires_at else None,
            "revoked_at": s.revoked_at.isoformat() + "Z" if s.revoked_at else None,
            "revoked_reason": s.revoked_reason,
            "is_active": s.revoked_at is None and to_utc(s.expires_at) > utc_now(),
        }
        for s in rows
    ]


@router.delete("/sessions/{session_id}")
async def revoke_my_session(
    session_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Revokes a specific session belonging to the authenticated user."""
    sess = (await db.execute(
        select(AuthSession).where(AuthSession.id == session_id, AuthSession.user_id == user.id)
    )).scalar_one_or_none()
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found.")
    sess.revoked_at = utc_now()
    sess.revoked_reason = "revoked_by_user"
    await db.commit()
    return {"status": "SUCCESS", "message": "Session revoked."}
