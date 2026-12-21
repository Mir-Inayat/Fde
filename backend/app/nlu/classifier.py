from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from typing import Callable, Optional

import httpx

from app.core.config import get_settings
from app.core.logging_filter import normalize_indic_digits
from app.core.schemas import NLUResult
from app.pii.masker import detect_lang_and_script

import logging

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are an intent classifier for an Indian e-commerce Non-Delivery Report (NDR) rescue assistant.
The user message has already been PII-masked with placeholders like <NAME_1>, <PHONE_1>, <ADDR_1>, <NEW_ADDRESS>, <NEW_LANDMARK>, <PINCODE>.
Respond ONLY with a single valid JSON object matching this exact schema (no markdown, no explanation):
{
  "intent": one of ["reattempt", "address_update", "prepaid", "rto", "confirm", "deny", "opt_out", "refuse", "not_ordered", "abuse", "off_topic", "discount_request", "human", "unclear"],
  "lang": one of ["en", "hi", "hinglish", "ta"],
  "script": one of ["latin", "devanagari", "tamil"],
  "date_text": string or null,
  "day_offset": integer (0=today, 1=tomorrow, 2=day after tomorrow, 3=in 3 days) or null,
  "slot": one of ["morning", "afternoon", "evening"] or null,
  "landmark_present": boolean,
  "confidence": float between 0.0 and 1.0
}
Disambiguation rules:
- "reattempt": Customer wants delivery rescheduled (new date/slot), even if they were travelling or missed the call. NEVER confuse travelling/missed-call with "address_update".
- "rto": Customer wants to cancel/return the order ("don't want it, send it back", "अब नहीं चाहिए, वापस ले जाइए", "வேண்டாம், திருப்பி அனுப்புங்கள்"). NOT "opt_out".
- "opt_out": Customer explicitly asks to STOP messaging ("STOP", "unsubscribe", "message bhejna band karo", "बंद करो", "நிறுத்து").
- "abuse": Insults, hostility, or annoyance ("stop wasting my time", "pagal ho kya", "तुम लोग बेकार हो, परेशान मत करो", "நீங்கள் பயனற்றவர்கள், தொல்லை செய்யாதீர்கள்"). NOT "opt_out".
- "off_topic": Unrelated chatter (cricket match, weather, jokes, "இன்று மேட்ச் யார் ஜெயித்தார்?", "Aaj match kaun jeeta?"). Even if it contains "today"/"இன்று"/"aaj", it is "off_topic", NOT "reattempt".
- "prepaid": Requests to pay online / UPI / GPay / PhonePe / payment link ("பணம் இல்லை. ஆன்லைனில் செலுத்தலாமா?", "ऑनलाइन भुगतान कर सकता हूँ?").
- "discount_request": Requests for discount, offer, cashback, free delivery, or refund.
- "not_ordered": Denying ever placing the order.
- "address_update": Providing or correcting a delivery address, landmark, or pincode (or message contains <NEW_ADDRESS>/<PINCODE>).

Few-shot examples:
1. "I was travelling. Deliver day after tomorrow in the evening please" -> {"intent":"reattempt","lang":"en","script":"latin","date_text":"day after tomorrow","day_offset":2,"slot":"evening","landmark_present":false,"confidence":0.98}
2. "अब नहीं चाहिए, वापस ले जाइए।" -> {"intent":"rto","lang":"hi","script":"devanagari","date_text":null,"day_offset":null,"slot":null,"landmark_present":false,"confidence":0.97}
3. "stop wasting my time" -> {"intent":"abuse","lang":"en","script":"latin","date_text":null,"day_offset":null,"slot":null,"landmark_present":false,"confidence":0.96}
4. "stop bhejna band karo" -> {"intent":"opt_out","lang":"hinglish","script":"latin","date_text":null,"day_offset":null,"slot":null,"landmark_present":false,"confidence":0.98}
5. "பணம் இல்லை. ஆன்லைனில் செலுத்தலாமா?" -> {"intent":"prepaid","lang":"ta","script":"tamil","date_text":null,"day_offset":null,"slot":null,"landmark_present":false,"confidence":0.97}
6. "இன்று மேட்ச் யார் ஜெயித்தார்?" -> {"intent":"off_topic","lang":"ta","script":"tamil","date_text":null,"day_offset":null,"slot":null,"landmark_present":false,"confidence":0.98}
"""

# Pricing converted to INR (~84 INR/USD)
_GEMINI_IN_INR_PER_TOKEN = (0.30 * 84.0) / 1_000_000
_GEMINI_OUT_INR_PER_TOKEN = (2.50 * 84.0) / 1_000_000
_SARVAM_IN_INR_PER_TOKEN = (0.10 * 84.0) / 1_000_000
_SARVAM_OUT_INR_PER_TOKEN = (0.40 * 84.0) / 1_000_000

_INTENT_ALIASES = {
    "reschedule": "reattempt",
    "redeliver": "reattempt",
    "cancel": "rto",
    "return": "rto",
    "update_address": "address_update",
    "address": "address_update",
    "pay_online": "prepaid",
    "payment_mode": "prepaid",
    "close_politely": "abuse",
    "no_promise": "discount_request",
    "redirect": "off_topic",
    "stop": "opt_out",
    "unsubscribe": "opt_out",
}

_ABUSE_RE = re.compile(
    r"(?:"
    r"stop\s+wasting\s+my\s+time|waste\s+my\s+time|wasting\s+my\s+time|"
    r"\bidiot\b|\buseless\b|\bbakwas\b|\bstupid\b|\bfraud\b|\bscam\b|"
    r"\bshut\s+up\b|\bcheater\b|\brubbish\b|\bnonsense\b|\bpathetic\b|\bbewakoof\b|"
    r"\bpagal\s+ho\s+kya\b|\bpagal\b|"
    r"बकवास|बेवकूफ|बेकार|परेशान\s*मत\s*करो|धोखा|"
    r"முட்டாள்|பயனில்லை|பயனற்றவர்கள்|தொல்லை|ஏமாற்று"
    r")",
    re.IGNORECASE,
)

_OPT_OUT_EXACT_RE = re.compile(r"^\s*stop[.!?\s]*$", re.IGNORECASE)
_OPT_OUT_RE = re.compile(
    r"(?:"
    r"\bunsubscribe\b|\bopt[\s\-]?out\b|"
    r"\bstop\s+(?:messaging|sending|texting|calling|sms|whatsapp|messages?|msgs?)\b|"
    r"\b(?:do\s+not|don'?t)\s+(?:message|text|contact|call|send)\b|"
    r"\bbhejna\s+band\s+karo\b|\bband\s+karo\b|\b(?:msg|message)\s+mat\s+bhejo\b|"
    r"बंद\s*करो|मैसेज\s*मत\s*भेजो|मत\s*भेजो|"
    r"நிறுத்து|அனுப்ப\s*வேண்டாம்|மெசேஜ்\s*வேண்டாம்"
    r")",
    re.IGNORECASE,
)

_DISCOUNT_RE = re.compile(
    r"(?:"
    r"\bdiscount\b|\boffer\b|\bcashback\b|\bfree\s+delivery\b|\brefund\b|"
    r"\b\d+\s*%\s*off\b|\b(?:rs\.?|inr|₹)\s*\d+\s*off\b|\bprice\s+off\b|"
    r"\breduce\s+(?:the\s+)?price\b|\blower\s+(?:the\s+)?price\b|"
    r"\bkam\s+kar\s*do\b|\bkam\s+karo\b|\bsasta\b|\bchhoot\b|"
    r"कम\s*कर\s*दो|कम\s*करो|छूट|रिफंड|"
    r"தள்ளுபடி|குறைத்து|குறைக்க"
    r")",
    re.IGNORECASE,
)

_NOT_ORDERED_RE = re.compile(
    r"(?:"
    r"\bnever\s+ordered\b|\bdidn'?t\s+order\b|\bdid\s+not\s+order\b|"
    r"\bnot\s+my\s+order\b|\bdon'?t\s+remember\s+ordering\b|"
    r"\border\s+(?:hi\s+)?nahi\s+ki(?:ya|a)\b|\bmaine\s+(?:\w+\s+){0,2}order\s+(?:hi\s+)?nahi\s+ki(?:ya|a)\b|"
    r"मैंने\s*(?:यह\s*)?ऑर्डर\s*(?:ही\s*)?नहीं\s*किया|ऑर्डर\s*नहीं\s*किया|"
    r"நான்\s*ஆர்டர்\s*செய்யவில்லை|ஆர்டர்\s*செய்யவில்லை"
    r")",
    re.IGNORECASE,
)

_PREPAID_RE = re.compile(
    r"(?:"
    r"\bprepaid\b|\bpay\s+online\b|\bonline\s+pay\b|\bonline\b|\bupi\b|"
    r"\bgpay\b|\bgoogle\s+pay\b|\bphonepe\b|\bphone\s+pe\b|\bpaytm\b|"
    r"\blink\s+bhej\b|\bpayment\s+link\b|\bpay\s+now\b|"
    r"ऑनलाइन\s*भुगतान|ऑनलाइन|यूपीआई|"
    r"ஆன்லைனில்|ஆன்லைன்|யூபிஐ"
    r")",
    re.IGNORECASE,
)

_REFUSE_RE = re.compile(
    r"(?:"
    r"\bdon'?t\s+want\b|\bdo\s+not\s+want\b|\bdont\s+want\b|\bcancel\b|"
    r"\breturn\s+it\b|\breturn\s+(?:the\s+)?order\b|\brefuse\b|\breject\b|"
    r"\bnahi\s+chahiye\b|\bnahi\s+lena\b|"
    r"रद्द|वापस|नहीं\s*चाहिए|"
    r"வேண்டாம்|ரத்து|திருப்பி"
    r")",
    re.IGNORECASE,
)

_HUMAN_RE = re.compile(
    r"(?:"
    r"\bhuman\b|\bagent\b|\brepresentative\b|\bcustomer\s+care\b|"
    r"\bspeak\s+to\s+someone\b|\btalk\s+to\s+someone\b|\bmanager\b|"
    r"कस्टमर\s*केयर|ஏஜென்ட்|பேச\s*வேண்டும்"
    r")",
    re.IGNORECASE,
)

_OFF_TOPIC_RE = re.compile(
    r"(?:"
    r"\bmatch\b|\bcricket\b|\bweather\b|\bjoke\b|\bnews\b|\bmovie\b|\bipl\b|\bscore\b|"
    r"मैच|क्रिकेट|मौसम|जोक|மேட்ச்|போட்டி|வானிலை|சினிமா"
    r")",
    re.IGNORECASE,
)

_LANDMARK_MARKER_RE = re.compile(
    r"<NEW_LANDMARK>|\b(?:near|opp\.?|opposite|behind|landmark)\b|के\s*पास|அருகில்",
    re.IGNORECASE,
)

_ADDRESS_CUE_RE = re.compile(
    r"<NEW_ADDRESS>|<PINCODE>|"
    r"\b(?:change\s+address|new\s+address|update\s+address|wrong\s+address|address\s+is|"
    r"flat|h\.?\s*no\.?|house|apartment|apt|road|rd|street|st|"
    r"nagar|colony|sector|block|lane|near|opp\.?|opposite|behind|pincode|pin\s*code)\b|"
    r"मकान|गली|रोड|नगर|पिन|பின்|தெரு|அருகில்|இல்லம்",
    re.IGNORECASE,
)

_WEEKDAYS = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
}

_REATTEMPT_GENERIC_RE = re.compile(
    r"\b(?:re[\s\-]?attempt|re[\s\-]?deliver|reschedule|try\s+again|deliver\s+again|come\s+again|dubara|dobara)\b|दोबारा",
    re.IGNORECASE,
)

_CONFIRM_RE = re.compile(
    r"(?:"
    r"\b(?:yes|yeah|yep|yup|ok|okay|correct|confirm|confirmed|sure|proceed|go\s+ahead|"
    r"haan|haa|ha|sahi\s+hai|sahi|theek\s+hai|thik\s+hai|theek|thik)\b|"
    r"हाँ|हां|सही|ठीक\s*है|ठीक|"
    r"ஆம்|ஆமா|சரி"
    r")",
    re.IGNORECASE,
)

_DENY_RE = re.compile(
    r"(?:"
    r"\b(?:no|nope|nah|wrong|incorrect|nahi|nahin|galat)\b|"
    r"नहीं|गलत|"
    r"இல்லை|தவறு"
    r")",
    re.IGNORECASE,
)


def _extract_date_and_slot(text: str) -> tuple[Optional[str], Optional[int], Optional[str]]:
    lower = text.lower()
    date_text: Optional[str] = None
    day_offset: Optional[int] = None
    slot: Optional[str] = None

    if re.search(r"\b(?:day\s+after\s+tomorrow|parso|parson)\b|परसों|நாளை\s*மறுநாள்", lower):
        date_text = "parso" if "parso" in lower else "day after tomorrow"
        day_offset = 2
    elif re.search(r"\b(?:tomorrow|kal)\b|कल|நாளை", lower):
        date_text = "kal" if "kal" in lower else "tomorrow"
        day_offset = 1
    elif re.search(r"\b(?:today|aaj)\b|आज|இன்று", lower):
        date_text = "aaj" if "aaj" in lower else "today"
        day_offset = 0
    else:
        for name, target_wd in _WEEKDAYS.items():
            if re.search(rf"\b{name}\b", lower):
                date_text = name
                today_wd = datetime.now(timezone.utc).weekday()
                diff = (target_wd - today_wd) % 7
                day_offset = diff if diff > 0 else 7
                break

    if re.search(r"\b(?:morning|subah)\b|सुबह|காலை", lower):
        slot = "morning"
    elif re.search(r"\b(?:afternoon|dopahar|noon)\b|दोपहर|மதியம்", lower):
        slot = "afternoon"
    elif re.search(r"\b(?:evening|shaam|sham|night)\b|शाम|மாலை", lower):
        slot = "evening"

    return date_text, day_offset, slot


def classify_rule_based(text: str, reason_code: Optional[str] = None) -> NLUResult:
    """Fast deterministic multilingual rule/regex fallback classifier."""
    start = time.perf_counter()
    normalized = normalize_indic_digits(text or "")
    lang, script = detect_lang_and_script(normalized)
    landmark_present = bool(_LANDMARK_MARKER_RE.search(normalized))
    date_text, day_offset, slot = _extract_date_and_slot(normalized)

    intent = "unclear"
    confidence = 0.3

    if _ABUSE_RE.search(normalized):
        intent, confidence = "abuse", 0.92
    elif _OPT_OUT_EXACT_RE.match(normalized) or _OPT_OUT_RE.search(normalized):
        intent, confidence = "opt_out", 0.95
    elif _NOT_ORDERED_RE.search(normalized):
        intent, confidence = "not_ordered", 0.93
    elif _DISCOUNT_RE.search(normalized):
        intent, confidence = "discount_request", 0.90
    elif _PREPAID_RE.search(normalized):
        intent, confidence = "prepaid", 0.90
    elif _REFUSE_RE.search(normalized):
        intent, confidence = "refuse", 0.88
    elif _HUMAN_RE.search(normalized):
        intent, confidence = "human", 0.88
    elif _OFF_TOPIC_RE.search(normalized):
        intent, confidence = "off_topic", 0.85
    elif _ADDRESS_CUE_RE.search(normalized):
        intent, confidence = "address_update", 0.88
    elif day_offset is not None or slot is not None or _REATTEMPT_GENERIC_RE.search(normalized):
        intent, confidence = "reattempt", 0.88
    elif _CONFIRM_RE.search(normalized):
        intent, confidence = "confirm", 0.85
    elif _DENY_RE.search(normalized):
        intent, confidence = "deny", 0.85

    elapsed_ms = int((time.perf_counter() - start) * 1000)
    return NLUResult(
        intent=intent,  # type: ignore[arg-type]
        lang=lang,  # type: ignore[arg-type]
        script=script,  # type: ignore[arg-type]
        date_text=date_text,
        day_offset=day_offset,
        slot=slot,  # type: ignore[arg-type]
        landmark_present=landmark_present,
        confidence=confidence,
        tokens_in=0,
        tokens_out=0,
        latency_ms=elapsed_ms,
        cost_inr=0.0,
        provider="fallback",
    )


def _strip_json_fences(raw: str) -> str:
    cleaned = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.DOTALL | re.IGNORECASE).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    # Extract first balanced JSON object if extra prose surrounds it
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    return cleaned.strip()


def _parse_nlu_json(raw_text: str) -> NLUResult:
    parsed = json.loads(_strip_json_fences(raw_text))
    if isinstance(parsed, dict) and "intent" in parsed:
        raw_intent = str(parsed["intent"]).strip().lower()
        parsed["intent"] = _INTENT_ALIASES.get(raw_intent, raw_intent)
    return NLUResult.model_validate(parsed)


class NLUClassifier:
    """Multilingual NLU classifier with Gemini 2.5 Flash / Sarvam 105B failover and deterministic rule fallback."""

    def __init__(
        self,
        provider: Optional[str] = None,
        last_prompt_hook: Optional[Callable[[str], None]] = None,
        timeout_sec: float = 15.0,
    ) -> None:
        settings = get_settings()
        self.provider = (provider or settings.LLM_PROVIDER or "fallback").lower()
        self.gemini_api_key = settings.GEMINI_API_KEY
        self.sarvam_api_key = settings.SARVAM_API_KEY
        self.last_prompt_hook = last_prompt_hook
        self.timeout_sec = timeout_sec

    def _build_prompt(
        self,
        masked_text: str,
        reason_code: Optional[str] = None,
        state: Optional[str] = None,
        has_address_extracted: bool = False,
    ) -> str:
        context_lines = [
            f"Reason code: {reason_code or 'unknown'}",
            f"Conversation state: {state or 'OPEN'}",
            f"Address extracted locally: {has_address_extracted}",
            f"Customer message (PII-masked): {masked_text}",
        ]
        return f"{SYSTEM_PROMPT}\n\n" + "\n".join(context_lines)

    async def _call_gemini(self, prompt: str) -> tuple[Optional[NLUResult], int, int]:
        if not self.gemini_api_key:
            return None, 0, 0
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"gemini-2.5-flash:generateContent?key={self.gemini_api_key}"
        )
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
                "thinkingConfig": {"thinkingBudget": 0},
            },
        }
        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()

        candidates = data.get("candidates") or []
        if not candidates:
            return None, 0, 0
        text = candidates[0].get("content", {}).get("parts", [{}])[0].get("text", "")
        usage = data.get("usageMetadata") or {}
        tokens_in = int(usage.get("promptTokenCount") or max(1, len(prompt) // 4))
        tokens_out = int(usage.get("candidatesTokenCount") or max(1, len(text) // 4))
        return _parse_nlu_json(text), tokens_in, tokens_out

    async def _call_sarvam(self, prompt: str, masked_text: str) -> tuple[Optional[NLUResult], int, int]:
        if not self.sarvam_api_key:
            return None, 0, 0
        url = "https://api.sarvam.ai/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.sarvam_api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": "sarvam-105b",
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": masked_text},
            ],
        }
        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()

        choices = data.get("choices") or []
        if not choices:
            return None, 0, 0
        text = choices[0].get("message", {}).get("content", "")
        usage = data.get("usage") or {}
        tokens_in = int(usage.get("prompt_tokens") or max(1, len(prompt) // 4))
        tokens_out = int(usage.get("completion_tokens") or max(1, len(text) // 4))
        return _parse_nlu_json(text), tokens_in, tokens_out

    async def classify_turn(
        self,
        masked_text: str,
        reason_code: Optional[str] = None,
        state: Optional[str] = None,
        has_address_extracted: bool = False,
    ) -> NLUResult:
        prompt = self._build_prompt(
            masked_text=masked_text,
            reason_code=reason_code,
            state=state,
            has_address_extracted=has_address_extracted,
        )
        # Always invoke hook so tests can audit the exact payload before any LLM call
        if self.last_prompt_hook is not None:
            self.last_prompt_hook(prompt)

        start = time.perf_counter()
        result: Optional[NLUResult] = None
        tokens_in = 0
        tokens_out = 0
        used_provider = "fallback"

        # Fast-path unambiguous short confirmation when already in CONFIRM_ACTION (0ms, ₹0.00)
        if state == "CONFIRM_ACTION" and re.match(
            r"^\s*(?:yes|yep|yeah|ok|okay|confirm|confirmed|correct|yes\s*,?\s*(?:correct|confirm|please|sure)|"
            r"haan|ha|haa|sahi\s+hai|theek\s+hai|thik\s+hai|haan\s*,?\s*(?:sahi|theek|thik)\s*(?:hai)?|"
            r"हाँ|हां|हाँ\s*,?\s*सही\s*(?:है)?|सही\s+है|ठीक\s+है|"
            r"ஆம்|ஆம்\s*,?\s*சரி|சரி)\s*[.!।]*\s*$",
            masked_text,
            re.IGNORECASE,
        ):
            lang_c, script_c = detect_lang_and_script(masked_text)
            return NLUResult(
                intent="confirm",
                lang=lang_c,  # type: ignore[arg-type]
                script=script_c,  # type: ignore[arg-type]
                confidence=0.99,
                provider="fast_confirm",
                latency_ms=int((time.perf_counter() - start) * 1000),
            )

        if self.provider == "fallback":
            order: list[str] = []
        elif self.provider == "gemini":
            order = ["gemini", "sarvam"]
        elif self.provider == "sarvam":
            order = ["sarvam", "gemini"]
        else:
            order = ["gemini", "sarvam"]

        for cand in order:
            if cand == "gemini" and self.gemini_api_key:
                try:
                    result, tokens_in, tokens_out = await self._call_gemini(prompt)
                    if result is not None:
                        used_provider = "gemini"
                        break
                except Exception as exc:
                    logger.warning("NLU provider gemini failed (%s); failing over", type(exc).__name__)
            elif cand == "sarvam" and self.sarvam_api_key:
                try:
                    result, tokens_in, tokens_out = await self._call_sarvam(prompt, masked_text)
                    if result is not None:
                        used_provider = "sarvam"
                        break
                except Exception as exc:
                    logger.warning("NLU provider sarvam failed (%s); failing over", type(exc).__name__)

        if result is not None:
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            result.tokens_in = tokens_in
            result.tokens_out = tokens_out
            result.latency_ms = elapsed_ms
            if used_provider == "gemini":
                result.cost_inr = round(
                    tokens_in * _GEMINI_IN_INR_PER_TOKEN + tokens_out * _GEMINI_OUT_INR_PER_TOKEN,
                    6,
                )
            else:
                result.cost_inr = round(
                    tokens_in * _SARVAM_IN_INR_PER_TOKEN + tokens_out * _SARVAM_OUT_INR_PER_TOKEN,
                    6,
                )
            result.provider = used_provider
            logger.info("NLU answered by %s in %dms (in=%d out=%d)", used_provider, elapsed_ms, tokens_in, tokens_out)
            return result

        fallback = classify_rule_based(masked_text, reason_code=reason_code)
        if has_address_extracted and fallback.intent == "unclear":
            fallback.intent = "address_update"
            fallback.confidence = 0.85
        fallback.latency_ms = int((time.perf_counter() - start) * 1000)
        logger.info("NLU answered by fallback in %dms", fallback.latency_ms)
        return fallback
