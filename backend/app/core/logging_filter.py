from __future__ import annotations

import logging
import re
import threading
from typing import Iterable

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_TAMIL_DIGITS = str.maketrans("௦௧௨௩௪௫௬௭௮௯", "0123456789")

_PHONE_RE = re.compile(r"(?:\+?91[\s\-]?)?[6-9]\d{4}[\s\-]?\d{5}\b")
_TMS_KEY_RE = re.compile(r"\btms_[A-Za-z0-9_\-]{6,}\b")
_SARVAM_KEY_RE = re.compile(r"\bsk_[A-Za-z0-9_\-]{6,}\b")
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9_\-\.]+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")

_DYNAMIC_SECRETS_LOCK = threading.Lock()
_DYNAMIC_SECRETS: set[str] = set()


def register_sensitive_values(values: Iterable[str]) -> None:
    """Register known vault PII or secrets so logs always redact them."""
    with _DYNAMIC_SECRETS_LOCK:
        for val in values:
            cleaned = (val or "").strip()
            if len(cleaned) >= 4:
                _DYNAMIC_SECRETS.add(cleaned)


def clear_sensitive_values() -> None:
    with _DYNAMIC_SECRETS_LOCK:
        _DYNAMIC_SECRETS.clear()


def normalize_indic_digits(text: str) -> str:
    return text.translate(_DEVANAGARI_DIGITS).translate(_TAMIL_DIGITS)


def redact_text(text: str) -> str:
    if not isinstance(text, str) or not text:
        return text

    out = _BEARER_RE.sub(r"\1<REDACTED_TOKEN>", text)
    out = _TMS_KEY_RE.sub("<REDACTED_TMS_KEY>", out)
    out = _SARVAM_KEY_RE.sub("<REDACTED_API_KEY>", out)
    out = _EMAIL_RE.sub("<REDACTED_EMAIL>", out)

    normalized = normalize_indic_digits(out)
    if normalized != out:
        # Check if Indic digits concealed a phone number; redact on normalized copy if matched.
        if _PHONE_RE.search(normalized):
            out = _PHONE_RE.sub("<REDACTED_PHONE>", normalized)
    else:
        out = _PHONE_RE.sub("<REDACTED_PHONE>", out)

    with _DYNAMIC_SECRETS_LOCK:
        secrets = sorted(_DYNAMIC_SECRETS, key=len, reverse=True)
    for s in secrets:
        if s in out:
            out = out.replace(s, "<REDACTED_PII>")
    return out


class RedactingLogFilter(logging.Filter):
    """Strips phone numbers, API keys, Bearer tokens, emails, and registered PII from logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            formatted = record.getMessage()
        except Exception:
            formatted = str(record.msg)
        record.msg = redact_text(formatted)
        record.args = ()
        if record.exc_text:
            record.exc_text = redact_text(record.exc_text)
        return True


def install_log_filter() -> RedactingLogFilter:
    flt = RedactingLogFilter()
    root = logging.getLogger()
    if not any(isinstance(f, RedactingLogFilter) for f in root.filters):
        root.addFilter(flt)
    for handler in root.handlers:
        if not any(isinstance(f, RedactingLogFilter) for f in handler.filters):
            handler.addFilter(flt)
    return flt
