from __future__ import annotations

import re
from typing import Any, Optional

from app.engine.templates import render

# Forbidden promise terms across en, hi (Devanagari), ta (Tamil).
FORBIDDEN_TERMS: tuple[str, ...] = (
    "refund",
    "discount",
    "cashback",
    "free delivery",
    "waive",
    "10% off",
    "money back",
    "रिफंड",
    "डिस्काउंट",
    "छूट",
    "मुफ्त डिलीवरी",
    "தள்ளுபடி",
    "இலவச டெலிவரி",
)

# Precompile ASCII word-boundary patterns; Indic scripts use substring match.
_FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str] | None]] = [
    (
        term,
        re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", re.IGNORECASE) if term.isascii() else None,
    )
    for term in FORBIDDEN_TERMS
]


class OutboundLintError(ValueError):
    """Raised when an outbound message violates policy."""


def lint_outbound_message(text: str, template_key: str) -> tuple[bool, Optional[str]]:
    """Block forbidden commercial promises unless explicitly stating we cannot offer them.

    Returns (ok, violation_reason).
    """
    if template_key == "no_promise":
        return True, None

    if not text:
        return True, None

    low = text.lower()
    for term, pattern in _FORBIDDEN_PATTERNS:
        if pattern is not None:
            if pattern.search(text):
                return False, f"forbidden_term:{term}"
        else:
            if term in low or term in text:
                return False, f"forbidden_term:{term}"
    return True, None


def safe_render(key: str, lang: str = "en", **kwargs: Any) -> str:
    """Render a template and enforce the outbound policy linter."""
    rendered = render(key, lang, **kwargs)
    ok, reason = lint_outbound_message(rendered, key)
    if not ok:
        raise OutboundLintError(f"Template '{key}' ({lang}) failed linter: {reason}")
    return rendered
