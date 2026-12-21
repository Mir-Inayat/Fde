from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from app.core.logging_filter import normalize_indic_digits
from app.pii.vault import PIIVault

_TAMIL_SCRIPT_RE = re.compile(r"[\u0B80-\u0BFF]")
_DEVANAGARI_SCRIPT_RE = re.compile(r"[\u0900-\u097F]")

_HINGLISH_MARKER_RE = re.compile(
    r"\b(?:"
    r"kal|parso|aaj|subah|dopahar|shaam|sham|"
    r"nahi|nahin|haan|haa|theek|thik|sahi|galat|"
    r"karo|karna|kardo|kar\s+do|bhejo|bhejna|bhej\s+do|band|"
    r"bhai|yaar|mera|meri|mere|maine|mujhe|aap|aapka|apna|"
    r"chahiye|bakwas|bewakoof|paisa|paise|kam|sasta|"
    r"pata|gali|makan|ghar|ke\s+paas|ke\s+pas|dubara|dobara"
    r")\b",
    re.IGNORECASE,
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_UPI_RE = re.compile(
    r"\b[A-Za-z0-9.\-_]{2,}@(?:"
    r"upi|okaxis|okhdfc|okhdfcbank|okicici|oksbi|okpaytm|ybl|ibl|axl|paytm|apl|fbl|"
    r"icici|sbi|hdfc|hdfcbank|kotak|axisbank|postbank|airtel|jio|slice|"
    r"jupiteraxis|idfcbank|barodampay|pnb|boi|federal|indus|rbl|yesbank"
    r")\b",
    re.IGNORECASE,
)
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s\-]?)?[6-9]\d{4}[\s\-]?\d{5}(?!\d)")

_PINCODE_6_RE = re.compile(r"(?<!\d)([1-9]\d{5})(?!\d)")
_PINCODE_5_LABELED_RE = re.compile(
    r"(?:pincode|pin\s*code|pin|पिन|பின்)\s*[:\-]?\s*(\d{5})(?!\d)",
    re.IGNORECASE,
)

_ADDRESS_CUE_ASCII_RE = re.compile(
    r"\b(?:"
    r"flat|h\.?\s*no\.?|house|apartment|apt|road|rd|street|st|"
    r"nagar|colony|sector|block|lane|near|opp\.?|opposite|behind|"
    r"pincode|pin\s*code|pin"
    r")\b",
    re.IGNORECASE,
)
_ADDRESS_CUE_INDIC_RE = re.compile(r"मकान|गली|रोड|नगर|पिन|के\s*पास|பின்|தெரு|அருகில்|இல்லம்")

_LANDMARK_RE = re.compile(
    r"(?:\b(?:near|opp\.?|opposite|behind|landmark)\b|के\s*पास|அருகில்)\s*[:\-]?\s*([^,;\n]+)",
    re.IGNORECASE,
)

_TRAILING_PIN_LABEL_RE = re.compile(
    r"(?:,?\s*(?:pincode|pin\s*code|pin|पिन|பின்)\s*[:\-]?\s*)?$",
    re.IGNORECASE,
)
_PIN_LABELED_ANY_RE = re.compile(
    r",?\s*(?:pincode|pin\s*code|pin|पिन|பின்)\s*[:\-]?\s*(?P<pin>\d{5,6})(?!\d)",
    re.IGNORECASE,
)
_PLACEHOLDER_TOKEN_RE = re.compile(r"^<[A-Z_0-9]+>$")


@dataclass
class MaskResult:
    masked_text: str
    extracted_address: Optional[dict] = None
    has_pincode_candidate: bool = False
    has_landmark: bool = False
    pincode_candidate: Optional[str] = None
    tokens_created: list[str] = field(default_factory=list)


def detect_lang_and_script(text: str) -> tuple[str, str]:
    """Detect language and script: Tamil, Devanagari Hindi, Hinglish, or English."""
    if not text:
        return ("en", "latin")
    if _TAMIL_SCRIPT_RE.search(text):
        return ("ta", "tamil")
    if _DEVANAGARI_SCRIPT_RE.search(text):
        return ("hi", "devanagari")
    if _HINGLISH_MARKER_RE.search(text):
        return ("hinglish", "latin")
    return ("en", "latin")


def _alloc_token(
    conversation_id: str,
    vault: PIIVault,
    existing: dict[str, str],
    prefix: str,
    category: str,
    raw_value: str,
    tokens_created: list[str],
) -> str:
    cleaned = raw_value.strip()
    for tok, val in existing.items():
        if tok.startswith(f"<{prefix}_") and val.lower() == cleaned.lower():
            if tok not in tokens_created:
                tokens_created.append(tok)
            return tok

    idx = 1
    while f"<{prefix}_{idx}>" in existing:
        idx += 1
    token = f"<{prefix}_{idx}>"
    vault.store(conversation_id, token, category, cleaned)
    existing[token] = cleaned
    if token not in tokens_created:
        tokens_created.append(token)
    return token


def _has_address_cues(text: str) -> bool:
    if _ADDRESS_CUE_ASCII_RE.search(text) or _ADDRESS_CUE_INDIC_RE.search(text):
        return True
    if _PINCODE_6_RE.search(text) or _PINCODE_5_LABELED_RE.search(text):
        return True
    return False


def _clean_segment(seg: str) -> str:
    out = seg.strip(" ,;:-.\t\n")
    out = _TRAILING_PIN_LABEL_RE.sub("", out).strip(" ,;:-.\t\n")
    return out


def mask_inbound(
    conversation_id: str,
    text: str,
    vault: PIIVault,
    collecting_address: bool = False,
) -> MaskResult:
    """Mask PII in inbound customer text and optionally extract address fields locally."""
    if not text:
        return MaskResult(masked_text="")

    # 1. Normalize Devanagari and Tamil digits to ASCII
    masked = normalize_indic_digits(text)
    tokens_created: list[str] = []

    # 2. Mask known values already stored in vault (longest match first, case-insensitive)
    existing = vault.get_all_tokens(conversation_id)
    known_items = sorted(
        (
            (tok, val)
            for tok, val in existing.items()
            if val and len(val.strip()) >= 2 and not _PLACEHOLDER_TOKEN_RE.match(val.strip())
        ),
        key=lambda item: len(item[1]),
        reverse=True,
    )
    for tok, val in known_items:
        pattern = re.compile(re.escape(val.strip()), re.IGNORECASE)
        if pattern.search(masked):
            masked = pattern.sub(tok, masked)
            if tok not in tokens_created:
                tokens_created.append(tok)

    # 3. Regex-mask emails, UPI IDs, and Indian phone numbers
    def _replace_email(match: re.Match[str]) -> str:
        return _alloc_token(conversation_id, vault, existing, "EMAIL", "email", match.group(0), tokens_created)

    def _replace_upi(match: re.Match[str]) -> str:
        return _alloc_token(conversation_id, vault, existing, "UPI", "upi", match.group(0), tokens_created)

    def _replace_phone(match: re.Match[str]) -> str:
        return _alloc_token(conversation_id, vault, existing, "PHONE", "phone", match.group(0), tokens_created)

    masked = _EMAIL_RE.sub(_replace_email, masked)
    masked = _UPI_RE.sub(_replace_upi, masked)
    masked = _PHONE_RE.sub(_replace_phone, masked)

    # 4. Local inbound address extractor
    extracted_address: Optional[dict] = None
    pincode_candidate: Optional[str] = None
    has_pincode_candidate = False
    has_landmark = False

    # Strip already-masked placeholder tokens before checking for fresh address cues
    text_without_tokens = re.sub(r"<[A-Z_0-9]+>", " ", masked)
    has_fresh_cues = _has_address_cues(text_without_tokens)
    already_has_addr_token = bool(re.search(r"<ADDR_\d+>", masked))

    _CONTROL_PHRASE_RE = re.compile(
        r"^\s*(?:stop|unsubscribe|opt[\s\-]?out|बंद\s*करो|रोको|நிறுத்து|yes|no|ok|okay|haan|nahi)\s*[.!?]*\s*$",
        re.IGNORECASE,
    )
    if (has_fresh_cues or (collecting_address and not already_has_addr_token)) and not (
        not has_fresh_cues and _CONTROL_PHRASE_RE.match(text_without_tokens)
    ):
        raw_for_addr = masked

        # Extract pincode candidate: 6-digit first, else labeled 5-digit
        pin_match_span: Optional[tuple[int, int]] = None
        m6 = _PINCODE_6_RE.search(raw_for_addr)
        if m6:
            pincode_candidate = m6.group(1)
            pin_match_span = m6.span(1)
        else:
            m5 = _PINCODE_5_LABELED_RE.search(raw_for_addr)
            if m5:
                pincode_candidate = m5.group(1)
                pin_match_span = m5.span(1)

        has_pincode_candidate = bool(pincode_candidate)

        # Extract landmark after near/opp/opposite/behind/landmark/के पास/அருகில்
        landmark: Optional[str] = None
        landmark_span: Optional[tuple[int, int]] = None
        lm_match = _LANDMARK_RE.search(raw_for_addr)
        if lm_match:
            lm_raw = lm_match.group(1)
            # Strip trailing pincode from landmark if present
            lm_clean = _PIN_LABELED_ANY_RE.sub("", lm_raw)
            if pincode_candidate:
                lm_clean = re.sub(rf"(?<!\d){re.escape(pincode_candidate)}(?!\d)", "", lm_clean)
            lm_clean = _clean_segment(lm_clean)
            if lm_clean and not _PLACEHOLDER_TOKEN_RE.match(lm_clean):
                landmark = lm_clean
                has_landmark = True
                # Span in raw_for_addr for just the landmark text
                start_in_group = lm_raw.find(lm_clean)
                if start_in_group >= 0:
                    ls = lm_match.start(1) + start_in_group
                    landmark_span = (ls, ls + len(lm_clean))

        # Extract line1: address line before landmark / pincode
        cut_end = len(raw_for_addr)
        if lm_match:
            cut_end = min(cut_end, lm_match.start())
        if pin_match_span:
            cut_end = min(cut_end, pin_match_span[0])
        line1_candidate = _clean_segment(raw_for_addr[:cut_end])
        # Also remove any labeled pin prefix remaining at end of line1
        line1_candidate = _TRAILING_PIN_LABEL_RE.sub("", line1_candidate).strip(" ,;:-.\t\n")

        # If line1 is just a placeholder token or empty, don't overwrite with placeholder
        line1: Optional[str] = None
        if line1_candidate and not _PLACEHOLDER_TOKEN_RE.match(line1_candidate):
            line1 = line1_candidate

        # Store raw values in vault and replace in masked_text
        if line1:
            vault.store(conversation_id, "<NEW_ADDRESS>", "address", line1)
            existing["<NEW_ADDRESS>"] = line1
            if "<NEW_ADDRESS>" not in tokens_created:
                tokens_created.append("<NEW_ADDRESS>")
            masked = re.sub(re.escape(line1), "<NEW_ADDRESS>", masked, count=1)

        if landmark:
            vault.store(conversation_id, "<NEW_LANDMARK>", "landmark", landmark)
            existing["<NEW_LANDMARK>"] = landmark
            if "<NEW_LANDMARK>" not in tokens_created:
                tokens_created.append("<NEW_LANDMARK>")
            masked = re.sub(re.escape(landmark), "<NEW_LANDMARK>", masked, count=1)

        if pincode_candidate:
            vault.store(conversation_id, "<PINCODE>", "pincode", pincode_candidate)
            existing["<PINCODE>"] = pincode_candidate
            if "<PINCODE>" not in tokens_created:
                tokens_created.append("<PINCODE>")
            masked = re.sub(rf"(?<!\d){re.escape(pincode_candidate)}(?!\d)", "<PINCODE>", masked)

        if line1 or landmark or pincode_candidate:
            extracted_address = {
                "line1": line1,
                "landmark": landmark,
                "pincode": pincode_candidate,
            }

    return MaskResult(
        masked_text=masked,
        extracted_address=extracted_address,
        has_pincode_candidate=has_pincode_candidate,
        has_landmark=has_landmark,
        pincode_candidate=pincode_candidate,
        tokens_created=tokens_created,
    )
