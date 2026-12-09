"""
Development / Demonstration Only Verification Support Endpoints
Provides local email inbox inspection and simulated DNS TXT publishing for reserved demo domains.
All inspection and simulation endpoints strictly return 404 in production.
"""

from typing import Optional
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from app.core.config import settings
from app.services.email_service import (
    list_dev_inbox_messages,
    mark_dev_inbox_read,
    clear_dev_inbox,
)
from app.services.dns_verification import (
    publish_simulated_dns_txt,
    is_reserved_demo_domain,
    RESERVED_DEMO_TLDS,
)

router = APIRouter(prefix="/dev", tags=["Development Verification"])


def _require_non_production() -> None:
    if settings.is_production:
        raise HTTPException(status_code=404, detail="Not found.")


class PublishDnsChallengeRequest(BaseModel):
    domain: str
    challenge_token: str


@router.get("/environment")
async def get_environment_mode():
    """Returns non-sensitive environment indicator for UI banner rendering."""
    if settings.is_production:
        return {
            "environment": "production",
            "is_dev_or_demo": False,
            "email_provider": "smtp",
            "dns_provider": "live_dns",
        }
    return {
        "environment": settings.ENVIRONMENT,
        "is_dev_or_demo": settings.is_dev_or_demo,
        "email_provider": settings.effective_email_provider,
        "dns_provider": settings.effective_dns_provider,
        "reserved_demo_tlds": list(RESERVED_DEMO_TLDS),
    }


@router.get("/inbox")
async def get_dev_inbox(email: Optional[str] = Query(None)):
    """Lists messages delivered to the local development inbox (disabled in production)."""
    _require_non_production()
    return {
        "provider": settings.effective_email_provider,
        "messages": list_dev_inbox_messages(recipient=email),
    }


@router.post("/inbox/{message_id}/read")
async def mark_message_read(message_id: str):
    _require_non_production()
    ok = mark_dev_inbox_read(message_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Message not found.")
    return {"status": "SUCCESS"}


@router.delete("/inbox")
async def purge_dev_inbox():
    _require_non_production()
    clear_dev_inbox()
    return {"status": "SUCCESS", "message": "Local development inbox cleared."}


@router.post("/dns/publish")
async def publish_dev_dns_record(payload: PublishDnsChallengeRequest):
    """
    Publishes a DNS TXT challenge to the simulated DNS store for reserved demo domains only.
    Strictly disabled in production and rejects real corporate domains.
    """
    _require_non_production()
    if settings.effective_dns_provider != "simulated":
        raise HTTPException(status_code=400, detail="Simulated DNS provider is not active.")
    if not is_reserved_demo_domain(payload.domain):
        raise HTTPException(
            status_code=400,
            detail=(
                f"Simulated DNS only permits reserved demonstration domains ({', '.join(RESERVED_DEMO_TLDS)}). "
                f"Use live DNS TXT records for real domains."
            ),
        )
    publish_simulated_dns_txt(payload.domain, payload.challenge_token)
    return {
        "status": "SUCCESS",
        "message": f"Published simulated DNS TXT challenge for reserved demo domain '{payload.domain}'.",
        "domain": payload.domain,
    }

