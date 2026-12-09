"""
OpsPilot Enterprise Authentication Email Service
Supports:
- Production: Live SMTP relay (`EMAIL_PROVIDER=smtp`)
- Development / Demo: Isolated local testing inbox (`EMAIL_PROVIDER=local_inbox`) or Mailpit (`EMAIL_PROVIDER=mailpit`)
"""

import os
import json
import uuid
import logging
import smtplib
import datetime
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from typing import Optional, Dict, List, Any
from app.core.config import settings

logger = logging.getLogger("opspilot.email_service")

# In-memory store of recent tokens for development / test inspection
LAST_DISPATCHED_EMAILS: Dict[str, Dict[str, str]] = {}
DEV_INBOX_MESSAGES: List[Dict[str, Any]] = []
_DEV_INBOX_FILE = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "dev_inbox.json")
)


def _load_dev_inbox() -> List[Dict[str, Any]]:
    if settings.is_production or os.getenv("PYTEST_CURRENT_TEST"):
        return DEV_INBOX_MESSAGES
    if os.path.exists(_DEV_INBOX_FILE):
        try:
            with open(_DEV_INBOX_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return data
        except Exception:
            pass
    return list(DEV_INBOX_MESSAGES)


def _save_dev_inbox(items: List[Dict[str, Any]]) -> None:
    if settings.is_production or os.getenv("PYTEST_CURRENT_TEST"):
        return
    try:
        with open(_DEV_INBOX_FILE, "w", encoding="utf-8") as f:
            json.dump(items[-100:], f, indent=2)
    except Exception as exc:
        logger.warning(f"Failed to persist dev_inbox.json: {exc}")


def list_dev_inbox_messages(recipient: Optional[str] = None) -> List[Dict[str, Any]]:
    """Returns dev inbox messages (strictly disabled in production)."""
    if settings.is_production:
        raise PermissionError("Development inbox is disabled in production.")
    items = _load_dev_inbox()
    if recipient:
        target = recipient.strip().lower()
        items = [m for m in items if m.get("to_email", "").lower() == target]
    return list(reversed(items))


def mark_dev_inbox_read(message_id: str) -> bool:
    if settings.is_production:
        raise PermissionError("Development inbox is disabled in production.")
    items = _load_dev_inbox()
    found = False
    for m in items:
        if m.get("id") == message_id:
            m["is_read"] = True
            found = True
    if found:
        _save_dev_inbox(items)
    return found


def clear_dev_inbox() -> None:
    if settings.is_production:
        raise PermissionError("Development inbox is disabled in production.")
    DEV_INBOX_MESSAGES.clear()
    if not os.getenv("PYTEST_CURRENT_TEST") and os.path.exists(_DEV_INBOX_FILE):
        try:
            os.remove(_DEV_INBOX_FILE)
        except OSError:
            pass


def _record_dev_inbox(
    to_email: str,
    subject: str,
    body_text: str,
    body_html: Optional[str],
    email_type: str,
    action_url: Optional[str] = None,
    token: Optional[str] = None,
) -> None:
    if settings.is_production:
        return
    entry = {
        "id": f"mail-{uuid.uuid4().hex[:10]}",
        "to_email": to_email.strip().lower(),
        "subject": subject,
        "body_text": body_text,
        "body_html": body_html,
        "email_type": email_type,
        "action_url": action_url,
        "token": token,
        "is_read": False,
        "provider": settings.effective_email_provider,
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    items = _load_dev_inbox()
    items.append(entry)
    if len(items) > 100:
        items = items[-100:]
    DEV_INBOX_MESSAGES[:] = items
    _save_dev_inbox(items)


def get_smtp_config():
    smtp_user = os.getenv("SMTP_USER", "").strip()
    smtp_pass = os.getenv("SMTP_PASSWORD", "").replace(" ", "").strip()
    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com").strip()
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_from = os.getenv("SMTP_FROM_EMAIL", smtp_user or "auth@opspilot.internal").strip()
    is_live = bool(
        settings.effective_email_provider == "smtp"
        and smtp_user
        and smtp_pass
        and not os.getenv("PYTEST_CURRENT_TEST")
    )
    return {
        "smtp_user": smtp_user,
        "smtp_pass": smtp_pass,
        "smtp_host": smtp_host,
        "smtp_port": smtp_port,
        "smtp_from": smtp_from,
        "is_live": is_live,
    }


def send_email_message(
    to_email: str,
    subject: str,
    body_text: str,
    body_html: Optional[str] = None,
    email_type: str = "general",
    action_url: Optional[str] = None,
    token: Optional[str] = None,
) -> bool:
    provider = settings.effective_email_provider

    if provider == "mailpit" and not settings.is_production and not os.getenv("PYTEST_CURRENT_TEST"):
        try:
            msg = MIMEMultipart("alternative")
            msg["From"] = os.getenv("SMTP_FROM_EMAIL", "auth@opspilot.internal")
            msg["To"] = to_email
            msg["Subject"] = subject
            msg.attach(MIMEText(body_text, "plain"))
            if body_html:
                msg.attach(MIMEText(body_html, "html"))
            with smtplib.SMTP(settings.MAILPIT_SMTP_HOST, settings.MAILPIT_SMTP_PORT, timeout=5) as server:
                server.send_message(msg)
            _record_dev_inbox(to_email, subject, body_text, body_html, email_type, action_url, token)
            logger.info(f"[MAILPIT EMAIL] Delivered to {to_email}: {subject}")
            return True
        except Exception as e:
            logger.warning(f"Mailpit SMTP unavailable ({e}); storing in local dev inbox.")

    cfg = get_smtp_config()
    if cfg["is_live"]:
        try:
            msg = MIMEMultipart("alternative")
            msg["From"] = cfg["smtp_from"]
            msg["To"] = to_email
            msg["Subject"] = subject
            msg.attach(MIMEText(body_text, "plain"))
            if body_html:
                msg.attach(MIMEText(body_html, "html"))

            with smtplib.SMTP(cfg["smtp_host"], cfg["smtp_port"], timeout=10) as server:
                server.starttls()
                server.login(cfg["smtp_user"], cfg["smtp_pass"])
                server.send_message(msg)
            logger.info(f"Successfully dispatched live email to {to_email}: {subject}")
            return True
        except Exception as e:
            if settings.is_production:
                logger.error(f"Production SMTP delivery failed for {to_email}: {e}")
                return False
            logger.warning(f"Live SMTP delivery failed ({e}); falling back to local dev inbox.")

    if settings.is_production:
        logger.error(f"Production SMTP credentials missing; cannot send email to {to_email}")
        return False

    _record_dev_inbox(to_email, subject, body_text, body_html, email_type, action_url, token)
    logger.info(f"[DEV LOCAL INBOX] To: {to_email} | Subject: {subject}")
    return True


def send_verification_email(to_email: str, full_name: str, verification_token: str, frontend_url: str = "http://localhost:5173") -> str:
    verify_url = f"{frontend_url}/login?verify_token={verification_token}"
    subject = "Verify your OpsPilot Enterprise Account"
    body_text = (
        f"Hello {full_name},\n\n"
        f"Thank you for registering for OpsPilot — Enterprise Autonomous AI Operations Platform.\n\n"
        f"Please verify your email address by opening the following link:\n"
        f"{verify_url}\n\n"
        f"Verification Token: {verification_token}\n\n"
        f"If you did not create this account, please ignore this email.\n"
    )
    body_html = f"""
    <div style="font-family: sans-serif; background: #070b14; color: #f1f5f9; padding: 24px; border-radius: 8px;">
        <h2 style="color: #10b981;">Verify your OpsPilot Account</h2>
        <p>Hello {full_name},</p>
        <p>Thank you for registering for OpsPilot. Please verify your email address to activate your access.</p>
        <p style="margin: 20px 0;">
            <a href="{verify_url}" style="background: #10b981; color: #020617; padding: 10px 20px; text-decoration: none; border-radius: 6px; font-weight: bold;">
                Verify Email Address
            </a>
        </p>
        <p style="color: #94a3b8; font-size: 12px;">Token: <code>{verification_token}</code></p>
    </div>
    """
    LAST_DISPATCHED_EMAILS[to_email.lower()] = {
        "type": "verification",
        "token": verification_token,
        "url": verify_url,
    }
    send_email_message(
        to_email, subject, body_text, body_html,
        email_type="verification", action_url=verify_url, token=verification_token,
    )
    return verify_url


def send_password_reset_email(to_email: str, full_name: str, reset_token: str, frontend_url: str = "http://localhost:5173") -> str:
    reset_url = f"{frontend_url}/login?reset_token={reset_token}"
    subject = "Reset your OpsPilot Password"
    body_text = (
        f"Hello {full_name},\n\n"
        f"We received a request to reset the password for your OpsPilot account.\n\n"
        f"To choose a new password, open the following link:\n"
        f"{reset_url}\n\n"
        f"Reset Token: {reset_token}\n\n"
        f"This link will expire in 30 minutes. If you did not request this, please disregard.\n"
    )
    body_html = f"""
    <div style="font-family: sans-serif; background: #070b14; color: #f1f5f9; padding: 24px; border-radius: 8px;">
        <h2 style="color: #f59e0b;">Reset your OpsPilot Password</h2>
        <p>Hello {full_name},</p>
        <p>Click below to securely reset your OpsPilot account password:</p>
        <p style="margin: 20px 0;">
            <a href="{reset_url}" style="background: #f59e0b; color: #020617; padding: 10px 20px; text-decoration: none; border-radius: 6px; font-weight: bold;">
                Reset Password
            </a>
        </p>
        <p style="color: #94a3b8; font-size: 12px;">Token: <code>{reset_token}</code> (Expires in 30 minutes)</p>
    </div>
    """
    LAST_DISPATCHED_EMAILS[to_email.lower()] = {
        "type": "reset",
        "token": reset_token,
        "url": reset_url,
    }
    send_email_message(
        to_email, subject, body_text, body_html,
        email_type="reset", action_url=reset_url, token=reset_token,
    )
    return reset_url


def send_invitation_email(to_email: str, company_name: str, inviter_name: str, invite_token: str, frontend_url: str = "http://localhost:5173") -> str:
    invite_url = f"{frontend_url}/accept-invite?token={invite_token}"
    subject = f"You have been invited to join {company_name} on OpsPilot"
    body_text = (
        f"Hello,\n\n"
        f"{inviter_name} has invited you to join {company_name} on OpsPilot.\n\n"
        f"Accept your invitation and configure your account here:\n"
        f"{invite_url}\n\n"
        f"Invitation Token: {invite_token}\n"
    )
    body_html = f"""
    <div style="font-family: sans-serif; background: #070b14; color: #f1f5f9; padding: 24px; border-radius: 8px;">
        <h2 style="color: #38bdf8;">Join {company_name} on OpsPilot</h2>
        <p>{inviter_name} invited you to collaborate on <strong>{company_name}</strong>.</p>
        <p style="margin: 20px 0;">
            <a href="{invite_url}" style="background: #38bdf8; color: #020617; padding: 10px 20px; text-decoration: none; border-radius: 6px; font-weight: bold;">
                Accept Organization Invitation
            </a>
        </p>
        <p style="color: #94a3b8; font-size: 12px;">Token: <code>{invite_token}</code></p>
    </div>
    """
    LAST_DISPATCHED_EMAILS[to_email.lower()] = {
        "type": "invitation",
        "token": invite_token,
        "url": invite_url,
    }
    send_email_message(
        to_email, subject, body_text, body_html,
        email_type="invitation", action_url=invite_url, token=invite_token,
    )
    return invite_url


def send_security_notification_email(to_email: str, full_name: str, event_summary: str) -> None:
    subject = "OpsPilot Security Notification"
    body_text = f"Hello {full_name},\n\nSecurity Event: {event_summary}\n\nIf you did not perform this action, contact your administrator immediately.\n"
    send_email_message(to_email, subject, body_text, None, email_type="security_alert")
