"""
OpsPilot Structured JSON Logging & Secret Redaction
Emits JSON-formatted logs with request_id, service name, and automatic secret scrubbing.
"""

import json
import logging
import re
import datetime
from contextvars import ContextVar

request_id_var: ContextVar[str] = ContextVar("opspilot_request_id", default="-")

_LOG_SECRET_PATTERNS = [
    (re.compile(r"ghp_[A-Za-z0-9]{16,}"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"gsk_[A-Za-z0-9]{16,}"), "[REDACTED_GROQ_KEY]"),
    (re.compile(r"sk-(?:or-)?[A-Za-z0-9\-_]{20,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"enc:v1:[A-Za-z0-9_\-=]{16,}"), "[REDACTED_ENCRYPTED_SECRET]"),
    (re.compile(r"(postgresql(?:\+asyncpg)?://[^:\s]+:)[^@\s]+(@)"), r"\1[REDACTED]\2"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/=]{16,}", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r'("?(?:password|secret|token|api_key)"?\s*[:=]\s*"?)[^"\s,}]+', re.IGNORECASE), r"\1[REDACTED]"),
]


def redact_log_text(text: str) -> str:
    if not text or not isinstance(text, str):
        return text
    out = text
    for pat, repl in _LOG_SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "service": "opspilot-backend",
            "level": record.levelname,
            "logger": record.name,
            "request_id": request_id_var.get(),
            "message": redact_log_text(record.getMessage()),
        }
        for field in ("method", "path", "status_code", "duration_ms", "error_category", "workspace_id", "user_id"):
            val = getattr(record, field, None)
            if val is not None:
                payload[field] = val
        if record.exc_info:
            payload["exception"] = redact_log_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


def setup_structured_logging(level: str = "INFO") -> None:
    root = logging.getLogger("opspilot")
    root.setLevel(getattr(logging, (level or "INFO").upper(), logging.INFO))
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonLogFormatter())
        root.addHandler(handler)
    else:
        for h in root.handlers:
            h.setFormatter(JsonLogFormatter())

