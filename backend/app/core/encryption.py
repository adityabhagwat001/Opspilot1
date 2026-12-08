"""
OpsPilot Application-Level Encryption at Rest
Provides authenticated encryption (Fernet: AES-128-CBC + HMAC-SHA256) with
key versioning ('enc:v1:') and seamless key rotation via MultiFernet.
"""

import base64
import hashlib
from typing import Dict, Any, List
from cryptography.fernet import Fernet, MultiFernet, InvalidToken
from app.core.config import settings

ENC_PREFIX = "enc:v1:"
SENSITIVE_DETAIL_KEYS = {
    "token",
    "access_token",
    "refresh_token",
    "client_secret",
    "api_key",
    "password",
    "secret",
}


def _normalize_fernet_key(raw_key: str) -> bytes:
    """Normalizes a 32-byte URL-safe base64 Fernet key or derives one via SHA-256."""
    raw = raw_key.strip().encode("utf-8")
    try:
        Fernet(raw)
        return raw
    except Exception:
        digest = hashlib.sha256(b"opspilot-enc-v1:" + raw).digest()
        return base64.urlsafe_b64encode(digest)


def _get_cipher() -> MultiFernet:
    primary_raw = (settings.ENCRYPTION_KEY or "").strip()
    if not primary_raw:
        # Development/test deterministic fallback distinct from JWT signing key
        primary_raw = f"dev-enc:{settings.SECRET_KEY}"
    keys: List[Fernet] = [Fernet(_normalize_fernet_key(primary_raw))]

    prev_raw = (settings.ENCRYPTION_PREVIOUS_KEYS or "").strip()
    if prev_raw:
        for k in prev_raw.split(","):
            if k.strip():
                keys.append(Fernet(_normalize_fernet_key(k)))
    return MultiFernet(keys)


def encrypt_secret(plaintext: str) -> str:
    """Encrypts a secret string using authenticated encryption with version prefix."""
    if not plaintext:
        return plaintext
    if plaintext.startswith(ENC_PREFIX):
        return plaintext
    token = _get_cipher().encrypt(plaintext.encode("utf-8")).decode("utf-8")
    return f"{ENC_PREFIX}{token}"


def decrypt_secret(value: str) -> str:
    """Decrypts an 'enc:v1:' secret string; safely passes through legacy plaintext."""
    if not value or not isinstance(value, str):
        return value
    if not value.startswith(ENC_PREFIX):
        return value
    raw_token = value[len(ENC_PREFIX):].encode("utf-8")
    try:
        return _get_cipher().decrypt(raw_token).decode("utf-8")
    except InvalidToken:
        return ""


def rotate_encrypted_secret(value: str) -> str:
    """Re-encrypts a secret under the current primary key."""
    if not value:
        return value
    if not value.startswith(ENC_PREFIX):
        return encrypt_secret(value)
    raw_token = value[len(ENC_PREFIX):].encode("utf-8")
    rotated = _get_cipher().rotate(raw_token).decode("utf-8")
    return f"{ENC_PREFIX}{rotated}"


def encrypt_dict_secrets(data: Dict[str, Any]) -> Dict[str, Any]:
    """Returns a copy of data with sensitive credential fields encrypted."""
    out = dict(data)
    for k, v in out.items():
        if k.lower() in SENSITIVE_DETAIL_KEYS and isinstance(v, str) and v:
            out[k] = encrypt_secret(v)
    return out


def decrypt_dict_secrets(data: Dict[str, Any]) -> Dict[str, Any]:
    """Returns a copy of data with encrypted credential fields decrypted."""
    out = dict(data)
    for k, v in out.items():
        if k.lower() in SENSITIVE_DETAIL_KEYS and isinstance(v, str) and v.startswith(ENC_PREFIX):
            out[k] = decrypt_secret(v)
    return out

