"""
RFC 6238 Time-Based One-Time Password (TOTP) & Recovery Code Utility
Pure Python stdlib implementation (HMAC-SHA1, Base32, 30-second steps, 6 digits).
"""

import os
import hmac
import time
import base64
import struct
import hashlib
import secrets
from typing import List, Tuple
from urllib.parse import quote


def generate_totp_secret(length: int = 20) -> str:
    """Generates a cryptographically random Base32 TOTP secret."""
    return base64.b32encode(os.urandom(length)).decode("ascii").rstrip("=")


def _normalize_b32(secret: str) -> bytes:
    cleaned = (secret or "").strip().replace(" ", "").upper()
    pad_len = (-len(cleaned)) % 8
    return base64.b32decode(cleaned + ("=" * pad_len))


def compute_totp_code(secret: str, for_time: int | None = None, step: int = 30, digits: int = 6) -> str:
    """Computes the 6-digit TOTP code for the given Unix timestamp."""
    ts = int(time.time()) if for_time is None else int(for_time)
    counter = ts // step
    key = _normalize_b32(secret)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code_int % (10 ** digits)).zfill(digits)


def verify_totp_code(secret: str, code: str, window: int = 1, step: int = 30) -> bool:
    """Verifies a 6-digit TOTP code within +/- `window` time steps."""
    cleaned_code = (code or "").strip().replace(" ", "")
    if not cleaned_code.isdigit() or len(cleaned_code) != 6:
        return False
    now = int(time.time())
    try:
        for offset in range(-window, window + 1):
            expected = compute_totp_code(secret, for_time=now + (offset * step), step=step)
            if hmac.compare_digest(cleaned_code, expected):
                return True
    except Exception:
        return False
    return False


def get_totp_uri(secret: str, account_email: str, issuer: str = "OpsPilot") -> str:
    """Builds an otpauth:// URI compatible with Google Authenticator, Microsoft Authenticator, and Authy."""
    label = quote(f"{issuer}:{account_email}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits=6&period=30"


def generate_recovery_codes(count: int = 8) -> Tuple[List[str], List[str]]:
    """Returns (plaintext_codes, sha256_hashed_codes)."""
    plain: List[str] = []
    hashed: List[str] = []
    for _ in range(count):
        raw = f"{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
        plain.append(raw)
        hashed.append(hashlib.sha256(raw.encode("utf-8")).hexdigest())
    return plain, hashed


def hash_recovery_code(code: str) -> str:
    return hashlib.sha256((code or "").strip().upper().encode("utf-8")).hexdigest()
