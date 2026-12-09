"""
Organization Domain Extraction & DNS TXT Ownership Verification Service
Supports:
- Production (`DNS_VERIFICATION_PROVIDER=live_dns`): Real DNS TXT lookup only.
- Development / Demo (`DNS_VERIFICATION_PROVIDER=simulated`): Controlled simulated TXT fixtures for reserved demo domains only.
"""

import os
import re
import json
import secrets
import httpx
from typing import Dict, List, Optional
from urllib.parse import urlparse
from app.core.config import settings

_DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
RESERVED_DEMO_TLDS = (".example", ".test", ".internal", ".local")

SIMULATED_DNS_TXT_RECORDS: Dict[str, List[str]] = {}
_DEV_DNS_FILE = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "dev_dns_records.json")
)


def normalize_domain(raw: Optional[str]) -> Optional[str]:
    """Extracts and normalizes a domain from a URL, email address, or hostname."""
    if not raw:
        return None
    val = raw.strip().lower()
    if "@" in val:
        val = val.split("@", 1)[1]
    elif "://" in val:
        parsed = urlparse(val)
        val = parsed.netloc or parsed.path
    val = val.split("/", 1)[0].split(":", 1)[0].strip(".")
    if val.startswith("www."):
        val = val[4:]
    if not val or not _DOMAIN_RE.match(val):
        return None
    return val


def is_reserved_demo_domain(domain: Optional[str]) -> bool:
    """Returns True only for reserved demonstration/test TLDs."""
    norm = normalize_domain(domain)
    if not norm:
        return False
    return any(norm.endswith(tld) for tld in RESERVED_DEMO_TLDS)


def _load_sim_dns() -> Dict[str, List[str]]:
    if settings.is_production or os.getenv("PYTEST_CURRENT_TEST"):
        return SIMULATED_DNS_TXT_RECORDS
    if os.path.exists(_DEV_DNS_FILE):
        try:
            with open(_DEV_DNS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return dict(SIMULATED_DNS_TXT_RECORDS)


def _save_sim_dns(data: Dict[str, List[str]]) -> None:
    if settings.is_production or os.getenv("PYTEST_CURRENT_TEST"):
        return
    try:
        with open(_DEV_DNS_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception:
        pass


def publish_simulated_dns_txt(domain: str, challenge_token: str) -> None:
    """
    Publishes a DNS TXT challenge to the local simulated DNS store.
    Strictly disabled in production and restricted to reserved demo domains.
    """
    if settings.is_production or settings.effective_dns_provider != "simulated":
        raise PermissionError("Simulated DNS verification is disabled in production.")
    norm = normalize_domain(domain)
    if not norm or not is_reserved_demo_domain(norm):
        raise ValueError(
            f"Simulated DNS only permits reserved demo domains ({', '.join(RESERVED_DEMO_TLDS)}). "
            f"Real domain '{domain}' cannot be simulated."
        )
    store = dict(_load_sim_dns())
    records = list(store.get(norm, []))
    if challenge_token not in records:
        records.append(challenge_token)
    store[norm] = records
    SIMULATED_DNS_TXT_RECORDS.clear()
    SIMULATED_DNS_TXT_RECORDS.update(store)
    _save_sim_dns(store)


def clear_simulated_dns_txt() -> None:
    SIMULATED_DNS_TXT_RECORDS.clear()
    if not os.getenv("PYTEST_CURRENT_TEST") and os.path.exists(_DEV_DNS_FILE):
        try:
            os.remove(_DEV_DNS_FILE)
        except OSError:
            pass


def generate_dns_challenge_token() -> str:
    """Generates a unique DNS TXT verification challenge value."""
    return f"opspilot-verify={secrets.token_urlsafe(24)}"


async def lookup_dns_txt_records(domain: str) -> List[str]:
    """
    Queries live DNS TXT records for `domain` (and `_opspilot-verify.<domain>`) using DNS-over-HTTPS.
    Returns a list of TXT record strings, or [] if unavailable/not found.
    """
    records: List[str] = []
    targets = [f"_opspilot-verify.{domain}", domain]
    async with httpx.AsyncClient(timeout=8.0) as client:
        for host in targets:
            try:
                resp = await client.get(
                    "https://cloudflare-dns.com/dns-query",
                    params={"name": host, "type": "TXT"},
                    headers={"Accept": "application/dns-json"},
                )
                if resp.status_code == 200:
                    data = resp.json()
                    for ans in data.get("Answer", []) or []:
                        if ans.get("type") == 16 and ans.get("data"):
                            records.append(str(ans["data"]).strip().strip('"'))
            except Exception:
                continue
    return records


async def verify_dns_txt_challenge(domain: str, expected_challenge: str) -> bool:
    """
    Checks whether `expected_challenge` is present for `domain`.
    In production (or `live_dns`), ONLY real DNS TXT records are queried.
    In development/demo (`simulated`), reserved demo domains also check `SIMULATED_DNS_TXT_RECORDS`.
    """
    if not domain or not expected_challenge:
        return False
    norm = normalize_domain(domain)
    if not norm:
        return False

    if not settings.is_production and settings.effective_dns_provider == "simulated":
        if is_reserved_demo_domain(norm):
            sim_records = _load_sim_dns().get(norm, [])
            if any(expected_challenge in rec for rec in sim_records):
                return True

    txt_records = await lookup_dns_txt_records(norm)
    return any(expected_challenge in rec for rec in txt_records)
