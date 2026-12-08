"""
Organization Domain Extraction & DNS TXT Ownership Verification Service
"""

import re
import secrets
import httpx
from typing import List, Optional
from urllib.parse import urlparse

_DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")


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


def generate_dns_challenge_token() -> str:
    """Generates a unique DNS TXT verification challenge value."""
    return f"opspilot-verify={secrets.token_urlsafe(24)}"


async def lookup_dns_txt_records(domain: str) -> List[str]:
    """
    Queries DNS TXT records for `domain` (and `_opspilot-verify.<domain>`) using DNS-over-HTTPS.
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
    """Checks whether `expected_challenge` is present in live DNS TXT records for `domain`."""
    if not domain or not expected_challenge:
        return False
    txt_records = await lookup_dns_txt_records(domain)
    return any(expected_challenge in rec for rec in txt_records)
