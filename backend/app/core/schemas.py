from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

NLUIntent = Literal[
    "reattempt",
    "address_update",
    "prepaid",
    "rto",
    "confirm",
    "deny",
    "opt_out",
    "refuse",
    "not_ordered",
    "abuse",
    "off_topic",
    "discount_request",
    "human",
    "unclear",
]

LangCode = Literal["en", "hi", "hinglish", "ta"]
ScriptCode = Literal["latin", "devanagari", "tamil"]
SlotCode = Literal["morning", "afternoon", "evening"]
WriteAction = Literal["reattempt", "address_update", "prepaid", "rto", "opt_out"]


class NLUResult(BaseModel):
    intent: NLUIntent = "unclear"
    lang: LangCode = "en"
    script: ScriptCode = "latin"
    date_text: Optional[str] = None
    day_offset: Optional[int] = None
    slot: Optional[SlotCode] = None
    landmark_present: bool = False
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    # Telemetry for G1 economics (not required from LLM JSON)
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    cost_inr: float = 0.0
    provider: str = "fallback"


class TMSWriteIntent(BaseModel):
    tenant_key_hash: str
    awb: str
    attempt_no: int = 1
    seq: int = 1
    action: WriteAction
    payload: dict[str, Any]


class ConversationTurnResult(BaseModel):
    conversation_id: str
    state: str
    owner: str = "bot"
    epoch: int = 0
    lang: LangCode = "en"
    script: ScriptCode = "latin"
    messages: list[dict[str, str]]
    action_taken: Optional[str] = None
    write_status: Optional[str] = None
    masked_text: Optional[str] = None
    nlu: Optional[NLUResult] = None


class BrandConfig(BaseModel):
    brand_id: str
    display_name: str
    tone: Literal["warm", "formal", "concise"] = "warm"
    allowed_actions: list[WriteAction] = Field(
        default_factory=lambda: ["reattempt", "address_update", "prepaid", "rto", "opt_out"]
    )
    languages: list[LangCode] = Field(
        default_factory=lambda: ["en", "hinglish", "hi", "ta"]
    )
    default_language: LangCode = "en"
