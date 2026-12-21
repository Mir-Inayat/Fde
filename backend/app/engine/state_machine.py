from __future__ import annotations

import datetime as dt
import json
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from cryptography.fernet import Fernet, InvalidToken

from app.core.brands import get_brand_config
from app.core.config import get_settings
from app.core.dates import next_valid_ist_date, resolve_ist_date, today_ist
from app.core.db import connect_db, hash_api_key
from app.core.logging_filter import normalize_indic_digits
from app.core.schemas import (
    ConversationTurnResult,
    LangCode,
    NLUResult,
    ScriptCode,
    SlotCode,
    TMSWriteIntent,
    WriteAction,
)
from app.engine.linter import safe_render
from app.engine.templates import normalize_lang
from app.nlu.classifier import NLUClassifier
from app.pii.masker import detect_lang_and_script, mask_inbound
from app.pii.vault import PIIVault
from app.tms.client import TMSClient, TMSClientError
from app.tms.ledger import WriteLedgerCoordinator
from app.tms.poller import upsert_ndr_event

logger = logging.getLogger(__name__)

# Exact standalone opt-out phrases (normalized lowercase stripped exact match).
EXACT_OPT_OUT_PHRASES: frozenset[str] = frozenset(
    {
        "stop",
        "unsubscribe",
        "opt out",
        "opt-out",
        "बंद करो",
        "रोको",
        "நிறுத்து",
    }
)

_PINCODE_6_RE = re.compile(r"\b([0-9]{6})\b")
_PINCODE_CANDIDATE_RE = re.compile(r"\b([0-9]{4,8})\b")

_SLOT_KEYWORDS: tuple[tuple[SlotCode, tuple[str, ...]], ...] = (
    ("morning", ("morning", "subah", "savere", "am", "सुबह", "காலை")),
    ("afternoon", ("afternoon", "dopahar", "dopehar", "noon", "दोपहर", "மதியம்")),
    ("evening", ("evening", "shaam", "sham", "pm", "शाम", "மாலை")),
)

_LANDMARK_KEYWORDS: tuple[str, ...] = (
    "near",
    "opp",
    "opposite",
    "behind",
    "beside",
    "next to",
    "landmark",
    "mandir",
    "temple",
    "masjid",
    "church",
    "school",
    "college",
    "hospital",
    "station",
    "metro",
    "mall",
    "bank",
    "atm",
    "petrol",
    "chowk",
    "circle",
    "park",
    "market",
    "plaza",
    "tower",
    "gate",
    "shop",
    "pharmacy",
    "bakery",
    "hotel",
    "पास",
    "सामने",
    "पीछे",
    "मंदिर",
    "मेट्रो",
    "अस्पताल",
    "स्कूल",
    "चौक",
    "அருகில்",
    "எதிரில்",
    "கோவில்",
    "பள்ளி",
    "கடை",
    "நிலையம்",
)

_ACTION_STATUS_MAP: dict[str, str] = {
    "reattempt": "RESCHEDULED",
    "address_update": "ADDRESS_UPDATED",
    "prepaid": "PREPAID_SWITCH",
    "rto": "RTO_REQUESTED",
    "opt_out": "OPTED_OUT",
}


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _normalize_opt_out(text: str) -> str:
    cleaned = (text or "").strip().lower()
    # Strip trailing punctuation like "STOP!" or "stop."
    cleaned = re.sub(r"[.!?,।]+$", "", cleaned).strip()
    return cleaned


def is_exact_opt_out(text: str) -> bool:
    return _normalize_opt_out(text) in EXACT_OPT_OUT_PHRASES


def _extract_slot_from_text(text: str) -> Optional[SlotCode]:
    low = (text or "").lower()
    for slot, keywords in _SLOT_KEYWORDS:
        for kw in keywords:
            if kw.isascii():
                if re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", low):
                    return slot
            else:
                if kw in low:
                    return slot
    return None


def _has_landmark_heuristic(text: str) -> bool:
    low = (text or "").lower()
    return any(kw in low for kw in _LANDMARK_KEYWORDS)


def _extract_pincode_candidate(text: str) -> Optional[str]:
    norm = normalize_indic_digits(text or "")
    m6 = _PINCODE_6_RE.search(norm)
    if m6:
        return m6.group(1)
    # Only treat non-6-digit sequence as pincode attempt when clearly shorter/longer than 6 and not a phone number (10+ digits)
    for m in _PINCODE_CANDIDATE_RE.finditer(norm):
        cand = m.group(1)
        if len(cand) in (4, 5, 7, 8):
            return cand
    return None


def _opening_template_key(reason_code: Optional[str]) -> str:
    rc = (reason_code or "").strip().upper()
    valid = {
        "CUSTOMER_NOT_REACHABLE",
        "ADDRESS_ISSUE",
        "FUTURE_DELIVERY_REQUESTED",
        "CUSTOMER_REFUSED",
        "COD_NOT_READY",
    }
    if rc in valid:
        return f"open_{rc}"
    return "open_default"


def _default_script_for_lang(lang: str) -> ScriptCode:
    if lang == "hi":
        return "devanagari"
    if lang == "ta":
        return "tamil"
    return "latin"


def _extract_script(result: Any, fallback: ScriptCode) -> ScriptCode:
    if isinstance(result, (tuple, list)) and len(result) >= 2:
        sc = str(result[1]).lower()
        if sc in ("latin", "devanagari", "tamil"):
            return sc  # type: ignore[return-value]
    return fallback


def _extract_lang(result: Any, fallback: LangCode) -> LangCode:
    if isinstance(result, (tuple, list)) and len(result) >= 1:
        lg = normalize_lang(str(result[0]))
        if lg in ("en", "hinglish", "hi", "ta"):
            return lg  # type: ignore[return-value]
    return fallback


class NDREngine:
    """Deterministic NDR rescue state machine with atomic takeover guard."""

    def __init__(
        self,
        db_path: Optional[Path | str] = None,
        nlu: Optional[NLUClassifier] = None,
        ledger: Optional[WriteLedgerCoordinator] = None,
    ) -> None:
        settings = get_settings()
        self.db_path = Path(db_path) if db_path is not None else None
        self.vault = PIIVault(db_path=self.db_path)
        self.nlu = nlu or NLUClassifier()
        self.ledger = ledger or WriteLedgerCoordinator(db_path=self.db_path)
        self._fernet = Fernet(settings.get_fernet_key())

    def encrypt_api_key(self, api_key: str) -> bytes:
        return self._fernet.encrypt((api_key or "").encode("utf-8"))

    def decrypt_api_key(self, token: bytes | str) -> str:
        raw = token.encode("utf-8") if isinstance(token, str) else token
        try:
            return self._fernet.decrypt(raw).decode("utf-8")
        except (InvalidToken, ValueError):
            return get_settings().TMS_API_KEY

    def _build_client(self, api_key: str, tms_client: Optional[TMSClient]) -> tuple[TMSClient, bool]:
        if tms_client is not None:
            return tms_client, False
        settings = get_settings()
        client = TMSClient(
            base_url=settings.TMS_BASE_URL,
            api_key=api_key,
            db_path=self.db_path,
        )
        return client, True

    async def _log_event(
        self,
        conn: Any,
        tenant_key_hash: str,
        awb: str,
        event_type: str,
        detail: Optional[dict[str, Any]] = None,
    ) -> None:
        await conn.execute(
            """
            INSERT INTO shipment_events (tenant_key_hash, awb, event_type, detail_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                tenant_key_hash,
                awb,
                event_type,
                json.dumps(detail or {}, ensure_ascii=False),
                _now_iso(),
            ),
        )

    async def _load_conversation(self, conversation_id: str) -> Optional[dict[str, Any]]:
        conn = await connect_db(self.db_path)
        try:
            cur = await conn.execute(
                """
                SELECT c.*, s.reason_code, s.brand, s.attempt_no, s.cod_amount,
                       s.payment_mode, s.pincode AS shipment_pincode, s.city AS shipment_city,
                       s.status AS shipment_status
                FROM conversations c
                JOIN shipments s
                  ON c.tenant_key_hash = s.tenant_key_hash AND c.awb = s.awb
                WHERE c.id = ?
                """,
                (conversation_id,),
            )
            row = await cur.fetchone()
            return dict(row) if row else None
        finally:
            await conn.close()

    def _render_for_customer(
        self,
        conversation_id: str,
        template_key: str,
        lang: str,
        **kwargs: Any,
    ) -> str:
        text = safe_render(template_key, lang, **kwargs)
        # Re-hydrate PII tokens like <NAME_1> only for outbound customer reply.
        return self.vault.render_placeholders(conversation_id, text)

    async def _commit_bot_turn(
        self,
        conversation_id: str,
        tenant_key_hash: str,
        awb: str,
        expected_epoch: int,
        bot_text: str,
        *,
        new_state: Optional[str] = None,
        lang: Optional[str] = None,
        script: Optional[str] = None,
        pending_action: Any = "__UNCHANGED__",
        pending_address: Any = "__UNCHANGED__",
        seq_increment: int = 0,
        low_confidence_count: Optional[int] = None,
        resolved_action: Optional[str] = None,
        resolved_at: Optional[str] = None,
        shipment_status: Optional[str] = None,
        opted_out: Optional[int] = None,
        payment_link: Optional[str] = None,
        reminder_increment: int = 0,
        tokens_in: int = 0,
        tokens_out: int = 0,
        cost_inr: float = 0.0,
        latency_ms: Optional[int] = None,
        event_detail: Optional[dict[str, Any]] = None,
        event_type: str = "state_transition",
    ) -> bool:
        """Atomically verify (owner == 'bot' AND epoch == expected_epoch) before committing bot reply."""
        now = _now_iso()
        conn = await connect_db(self.db_path)
        try:
            await conn.execute("BEGIN IMMEDIATE")
            cur = await conn.execute(
                "SELECT owner, epoch, state, seq, reminder_count, tokens_in, tokens_out, cost_inr "
                "FROM conversations WHERE id = ?",
                (conversation_id,),
            )
            row = await cur.fetchone()
            if row is None or row["owner"] != "bot" or row["epoch"] != expected_epoch:
                await conn.execute("ROLLBACK")
                return False

            prev_state = row["state"]
            target_state = new_state or prev_state
            new_seq = int(row["seq"]) + seq_increment
            new_reminder = int(row["reminder_count"]) + reminder_increment

            updates: list[str] = [
                "state = ?",
                "seq = ?",
                "reminder_count = ?",
                "tokens_in = tokens_in + ?",
                "tokens_out = tokens_out + ?",
                "cost_inr = cost_inr + ?",
                "updated_at = ?",
            ]
            params: list[Any] = [target_state, new_seq, new_reminder, tokens_in, tokens_out, cost_inr, now]

            if lang is not None:
                updates.append("active_lang = ?")
                params.append(lang)
            if script is not None:
                updates.append("active_script = ?")
                params.append(script)
            if pending_action != "__UNCHANGED__":
                updates.append("pending_action_json = ?")
                params.append(json.dumps(pending_action, ensure_ascii=False) if pending_action is not None else None)
            if pending_address != "__UNCHANGED__":
                updates.append("pending_address_json = ?")
                params.append(json.dumps(pending_address, ensure_ascii=False) if pending_address is not None else None)
            if low_confidence_count is not None:
                updates.append("low_confidence_count = ?")
                params.append(low_confidence_count)
            if resolved_action is not None:
                updates.append("resolved_action = ?")
                params.append(resolved_action)
            if resolved_at is not None:
                updates.append("resolved_at = ?")
                params.append(resolved_at)

            params.append(conversation_id)
            await conn.execute(
                f"UPDATE conversations SET {', '.join(updates)} WHERE id = ?",
                params,
            )

            if bot_text:
                await conn.execute(
                    """
                    INSERT INTO messages (conversation_id, role, text, epoch_at_write, latency_ms, created_at)
                    VALUES (?, 'bot', ?, ?, ?, ?)
                    """,
                    (conversation_id, bot_text, expected_epoch, latency_ms, now),
                )

            if shipment_status is not None or opted_out is not None or payment_link is not None:
                s_updates = ["updated_at = ?"]
                s_params: list[Any] = [now]
                if shipment_status is not None:
                    s_updates.append("status = ?")
                    s_params.append(shipment_status)
                if opted_out is not None:
                    s_updates.append("opted_out = ?")
                    s_params.append(opted_out)
                if payment_link is not None:
                    s_updates.append("payment_link = ?")
                    s_params.append(payment_link)
                s_params.extend([tenant_key_hash, awb])
                await conn.execute(
                    f"UPDATE shipments SET {', '.join(s_updates)} WHERE tenant_key_hash = ? AND awb = ?",
                    s_params,
                )

            if new_state and new_state != prev_state:
                detail = {"from": prev_state, "to": target_state}
                if event_detail:
                    detail.update(event_detail)
                await self._log_event(conn, tenant_key_hash, awb, event_type, detail)
            elif event_detail:
                await self._log_event(conn, tenant_key_hash, awb, event_type, event_detail)

            await conn.commit()
            return True
        except Exception:
            await conn.execute("ROLLBACK")
            raise
        finally:
            await conn.close()

    async def _save_customer_message(
        self,
        conversation_id: str,
        raw_text: str,
        masked_text: str,
        nlu_result: Optional[NLUResult] = None,
        epoch_at_write: Optional[int] = None,
    ) -> None:
        conn = await connect_db(self.db_path)
        try:
            await conn.execute(
                """
                INSERT INTO messages (conversation_id, role, text, masked_text, nlu_json, epoch_at_write, created_at)
                VALUES (?, 'customer', ?, ?, ?, ?, ?)
                """,
                (
                    conversation_id,
                    raw_text,
                    masked_text,
                    nlu_result.model_dump_json() if nlu_result else None,
                    epoch_at_write,
                    _now_iso(),
                ),
            )
            await conn.commit()
        finally:
            await conn.close()

    async def _verify_still_bot_owned(self, conversation_id: str, expected_epoch: int) -> bool:
        conn = await connect_db(self.db_path)
        try:
            cur = await conn.execute(
                "SELECT owner, epoch FROM conversations WHERE id = ?",
                (conversation_id,),
            )
            row = await cur.fetchone()
            return bool(row and row["owner"] == "bot" and row["epoch"] == expected_epoch)
        finally:
            await conn.close()

    async def _fetch_ndr_and_shipment(
        self, client: TMSClient, awb: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        shipment: dict[str, Any] = {}
        ndr: dict[str, Any] = {}
        try:
            shipment = await client.get_shipment(awb)
        except TMSClientError:
            logger.warning("get_shipment failed for awb=%s, falling back to list_ndrs", awb)

        try:
            ndr_resp = await client.list_ndrs(status="open", awb=awb, page=1, per_page=5)
            items = ndr_resp.get("data") or []
            if items:
                ndr = items[0]
        except TMSClientError:
            logger.warning("list_ndrs failed for awb=%s", awb)

        if not shipment and not ndr:
            raise TMSClientError(f"AWB {awb} not found on TMS")
        return ndr, shipment

    async def start_conversation(
        self,
        awb: str,
        tms_api_key: str,
        channel: str = "web_chat",
        tms_client: Optional[TMSClient] = None,
    ) -> ConversationTurnResult:
        client, should_close = self._build_client(tms_api_key, tms_client)
        try:
            ndr, shipment = await self._fetch_ndr_and_shipment(client, awb)
        finally:
            if should_close:
                await client.aclose()

        tenant_key_hash = hash_api_key(tms_api_key)

        # Build merged NDR record for upsert_ndr_event
        merged_ndr: dict[str, Any] = dict(ndr)
        merged_ndr.setdefault("awb", shipment.get("awb") or awb)
        merged_ndr.setdefault("brand", shipment.get("brand") or "Dellivery Partner")
        merged_ndr.setdefault("payment_mode", shipment.get("payment_mode") or "COD")
        merged_ndr.setdefault("cod_amount", shipment.get("cod_amount") or 0)
        merged_ndr.setdefault("address", shipment.get("address") or {})
        if "reason_code" not in merged_ndr:
            timeline = shipment.get("timeline") or []
            reason = "CUSTOMER_NOT_REACHABLE"
            for ev in timeline:
                if ev.get("event") == "DELIVERY_FAILED" and ev.get("detail"):
                    reason = str(ev["detail"])
                    break
            merged_ndr["reason_code"] = reason
        merged_ndr.setdefault("attempt_no", 1)

        await upsert_ndr_event(tenant_key_hash, merged_ndr, db_path=self.db_path)

        brand_name = str(merged_ndr.get("brand") or "Dellivery Partner")
        brand_cfg = await get_brand_config(brand_name, db_path=self.db_path)

        customer = merged_ndr.get("customer") or {}
        pref_lang = customer.get("preferred_language")
        initial_lang = normalize_lang(pref_lang) if pref_lang else brand_cfg.default_language
        if initial_lang not in ("en", "hinglish", "hi", "ta"):
            initial_lang = "en"
        initial_script = _default_script_for_lang(initial_lang)

        conversation_id = str(uuid.uuid4())
        now = _now_iso()

        # Insert conversation row first so pii_vault FK constraint holds on PostgreSQL
        conn = await connect_db(self.db_path)
        try:
            await conn.execute(
                """
                INSERT INTO conversations (
                    id, tenant_key_hash, awb, tms_api_key_enc, channel, state, owner, epoch,
                    active_lang, active_script, reminder_count, seq, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'OPEN', 'bot', 0, ?, ?, 0, 1, ?, ?)
                """,
                (
                    conversation_id,
                    tenant_key_hash,
                    merged_ndr["awb"],
                    self.encrypt_api_key(tms_api_key),
                    channel,
                    initial_lang,
                    initial_script,
                    now,
                    now,
                ),
            )
            await conn.commit()
        finally:
            await conn.close()

        # Store customer PII in Fernet vault
        cust_name = customer.get("name") or ""
        cust_phone = customer.get("phone") or ""
        addr_obj = merged_ndr.get("address") or {}
        addr_line1 = addr_obj.get("line1") or ""

        if cust_name:
            self.vault.store(conversation_id, "<NAME_1>", "name", str(cust_name))
        if cust_phone:
            self.vault.store(conversation_id, "<PHONE_1>", "phone", str(cust_phone))
        if addr_line1:
            self.vault.store(conversation_id, "<ADDR_1>", "address", str(addr_line1))

        reason_code = str(merged_ndr.get("reason_code") or "CUSTOMER_NOT_REACHABLE")
        tpl_key = _opening_template_key(reason_code)
        cod_amount = merged_ndr.get("cod_amount") or 0
        if isinstance(cod_amount, float) and cod_amount.is_integer():
            cod_amount_display = str(int(cod_amount))
        else:
            cod_amount_display = str(cod_amount)

        opening_text = self._render_for_customer(
            conversation_id,
            tpl_key,
            initial_lang,
            name="<NAME_1>" if cust_name else "Customer",
            brand=brand_cfg.display_name,
            awb=merged_ndr["awb"],
            cod_amount=cod_amount_display,
        )

        await self._commit_bot_turn(
            conversation_id,
            tenant_key_hash,
            merged_ndr["awb"],
            expected_epoch=0,
            bot_text=opening_text,
            new_state="AWAITING_REPLY",
            lang=initial_lang,
            script=initial_script,
            event_detail={"reason_code": reason_code, "template": tpl_key},
        )

        return ConversationTurnResult(
            conversation_id=conversation_id,
            state="AWAITING_REPLY",
            owner="bot",
            epoch=0,
            lang=initial_lang,  # type: ignore[arg-type]
            script=initial_script,
            messages=[{"text": opening_text}],
            action_taken=None,
            write_status=None,
            nlu=None,
        )

    async def _execute_write(
        self,
        conv: dict[str, Any],
        action: WriteAction,
        payload: dict[str, Any],
        tms_client: Optional[TMSClient],
    ) -> tuple[str, dict[str, Any]]:
        api_key = self.decrypt_api_key(conv["tms_api_key_enc"])
        client, should_close = self._build_client(api_key, tms_client)
        intent = TMSWriteIntent(
            tenant_key_hash=conv["tenant_key_hash"],
            awb=conv["awb"],
            attempt_no=int(conv["attempt_no"] or 1),
            seq=int(conv["seq"] or 1),
            action=action,
            payload=payload,
        )
        try:
            ledger_row = await self.ledger.execute(client, intent)
        finally:
            if should_close:
                await client.aclose()

        status = str(ledger_row.get("status") or "UNKNOWN")
        resp_json = ledger_row.get("response_json")
        if isinstance(resp_json, str):
            try:
                resp_data = json.loads(resp_json)
            except json.JSONDecodeError:
                resp_data = {}
        elif isinstance(resp_json, dict):
            resp_data = resp_json
        else:
            resp_data = {}
        return status, resp_data

    async def handle_customer_message(
        self,
        conversation_id: str,
        text: str,
        tms_client: Optional[TMSClient] = None,
    ) -> ConversationTurnResult:
        t0 = time.monotonic()
        conv = await self._load_conversation(conversation_id)
        if conv is None:
            raise ValueError(f"Conversation not found: {conversation_id}")

        expected_epoch = int(conv["epoch"])
        tenant_key_hash = conv["tenant_key_hash"]
        awb = conv["awb"]
        state = str(conv["state"])
        lang: LangCode = normalize_lang(conv.get("active_lang"))  # type: ignore[assignment]
        script: ScriptCode = str(conv.get("active_script") or "latin")  # type: ignore[assignment]

        # Atomic check: if human took over, never overwrite or reply.
        if conv["owner"] != "bot":
            return ConversationTurnResult(
                conversation_id=conversation_id,
                state=state,
                owner=str(conv["owner"]),
                epoch=expected_epoch,
                lang=lang,
                script=script,
                messages=[],
                action_taken=None,
                write_status=None,
                nlu=None,
            )

        # Already opted out — remain silent
        if state == "OPTED_OUT":
            await self._save_customer_message(conversation_id, text, text, None, expected_epoch)
            return ConversationTurnResult(
                conversation_id=conversation_id,
                state="OPTED_OUT",
                owner="bot",
                epoch=expected_epoch,
                lang=lang,
                script=script,
                messages=[],
                action_taken=None,
                write_status=None,
                nlu=None,
            )

        # Stage 1: Exact standalone STOP / opt-out gate
        if is_exact_opt_out(text):
            detected = detect_lang_and_script(text)
            lang = _extract_lang(detected, lang)
            script = _extract_script(detected, script)
            await self._save_customer_message(conversation_id, text, text, None, expected_epoch)

            if not await self._verify_still_bot_owned(conversation_id, expected_epoch):
                return ConversationTurnResult(
                    conversation_id=conversation_id,
                    state=state,
                    owner="human",
                    epoch=expected_epoch,
                    lang=lang,
                    script=script,
                    messages=[],
                )

            write_status, _ = await self._execute_write(conv, "opt_out", {}, tms_client)
            reply = self._render_for_customer(conversation_id, "done_opt_out", lang, awb=awb)
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            committed = await self._commit_bot_turn(
                conversation_id,
                tenant_key_hash,
                awb,
                expected_epoch,
                reply,
                new_state="OPTED_OUT",
                lang=lang,
                script=script,
                pending_action=None,
                resolved_action="opt_out",
                resolved_at=_now_iso(),
                shipment_status="OPTED_OUT",
                opted_out=1,
                latency_ms=elapsed_ms,
                event_type="opt_out",
                event_detail={"trigger": "exact_stop", "write_status": write_status},
            )
            return ConversationTurnResult(
                conversation_id=conversation_id,
                state="OPTED_OUT" if committed else state,
                owner="bot" if committed else "human",
                epoch=expected_epoch,
                lang=lang,
                script=script,
                messages=[{"text": reply}] if committed else [],
                action_taken="opt_out" if committed else None,
                write_status=write_status if committed else None,
            )

        # Dual-layer PII masking before NLU
        collecting_addr = (
            state in ("COLLECTING_ADDRESS", "AWAITING_PINCODE")
            or str(conv.get("reason_code") or "").upper() == "ADDRESS_ISSUE"
        )
        mask_result = mask_inbound(
            conversation_id,
            text,
            self.vault,
            collecting_address=collecting_addr,
        )
        masked_text = mask_result.masked_text
        detected_lang = normalize_lang(getattr(mask_result, "lang", None) or lang)
        detected_script = getattr(mask_result, "script", None) or script
        if detected_lang in ("en", "hinglish", "hi", "ta"):
            lang = detected_lang  # type: ignore[assignment]
        if detected_script in ("latin", "devanagari", "tamil"):
            script = detected_script  # type: ignore[assignment]

        # Run NLU classifier on masked text ONLY
        has_addr_extracted = bool(getattr(mask_result, "extracted_address", None))
        nlu_result = await self.nlu.classify_turn(
            masked_text,
            reason_code=str(conv.get("reason_code") or ""),
            state=state,
            has_address_extracted=has_addr_extracted,
        )
        # Prefer detected script/lang from NLU if valid & non-ambiguous
        if nlu_result.lang in ("en", "hinglish", "hi", "ta"):
            lang = nlu_result.lang
        if nlu_result.script in ("latin", "devanagari", "tamil"):
            script = nlu_result.script

        await self._save_customer_message(conversation_id, text, masked_text, nlu_result, expected_epoch)

        tokens_in = int(nlu_result.tokens_in or 0)
        tokens_out = int(nlu_result.tokens_out or 0)
        cost_inr = float(nlu_result.cost_inr or 0.0)

        # Load brand policy
        brand_cfg = await get_brand_config(conv.get("brand"), db_path=self.db_path)

        pending_action: Optional[dict[str, Any]] = None
        if conv.get("pending_action_json"):
            try:
                pending_action = json.loads(conv["pending_action_json"])
            except json.JSONDecodeError:
                pending_action = None

        pending_address: dict[str, Any] = {}
        if conv.get("pending_address_json"):
            try:
                pending_address = json.loads(conv["pending_address_json"]) or {}
            except json.JSONDecodeError:
                pending_address = {}

        intent = nlu_result.intent
        extracted_addr = getattr(mask_result, "extracted_address", None) or {}
        low_conf = int(conv.get("low_confidence_count") or 0)

        # Check explicit numeric/pincode input while awaiting pincode or address
        pincode_cand = extracted_addr.get("pincode") or _extract_pincode_candidate(text)
        slot_cand = nlu_result.slot or _extract_slot_from_text(text)

        # Helper to build final return
        async def _finish(
            reply_text: str,
            *,
            new_state: Optional[str] = None,
            new_pending_action: Any = "__UNCHANGED__",
            new_pending_address: Any = "__UNCHANGED__",
            seq_inc: int = 0,
            action_taken: Optional[str] = None,
            write_status: Optional[str] = None,
            shipment_status: Optional[str] = None,
            opted_out: Optional[int] = None,
            payment_link: Optional[str] = None,
            resolved_action: Optional[str] = None,
            resolved_at: Optional[str] = None,
            new_low_conf: Optional[int] = None,
            event_type: str = "state_transition",
            event_detail: Optional[dict[str, Any]] = None,
        ) -> ConversationTurnResult:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            committed = await self._commit_bot_turn(
                conversation_id,
                tenant_key_hash,
                awb,
                expected_epoch,
                reply_text,
                new_state=new_state,
                lang=lang,
                script=script,
                pending_action=new_pending_action,
                pending_address=new_pending_address,
                seq_increment=seq_inc,
                low_confidence_count=new_low_conf,
                resolved_action=resolved_action,
                resolved_at=resolved_at,
                shipment_status=shipment_status,
                opted_out=opted_out,
                payment_link=payment_link,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cost_inr=cost_inr,
                latency_ms=elapsed_ms,
                event_type=event_type,
                event_detail=event_detail,
            )
            return ConversationTurnResult(
                conversation_id=conversation_id,
                state=(new_state or state) if committed else state,
                owner="bot" if committed else "human",
                epoch=expected_epoch,
                lang=lang,
                script=script,
                messages=[{"text": reply_text}] if (committed and reply_text) else [],
                action_taken=action_taken if committed else None,
                write_status=write_status if committed else None,
                nlu=nlu_result,
            )

        # ------------------------------------------------------------------
        # High-priority safety / non-transactional intents
        # ------------------------------------------------------------------
        if intent == "opt_out":
            if not await self._verify_still_bot_owned(conversation_id, expected_epoch):
                return ConversationTurnResult(
                    conversation_id=conversation_id, state=state, owner="human",
                    epoch=expected_epoch, lang=lang, script=script, messages=[], nlu=nlu_result,
                )
            write_status, _ = await self._execute_write(conv, "opt_out", {}, tms_client)
            reply = self._render_for_customer(conversation_id, "done_opt_out", lang, awb=awb)
            return await _finish(
                reply,
                new_state="OPTED_OUT",
                new_pending_action=None,
                action_taken="opt_out",
                write_status=write_status,
                shipment_status="OPTED_OUT",
                opted_out=1,
                resolved_action="opt_out",
                resolved_at=_now_iso(),
                event_type="opt_out",
                event_detail={"trigger": "nlu_opt_out", "write_status": write_status},
            )

        if intent == "abuse":
            reply = self._render_for_customer(conversation_id, "close_politely", lang, awb=awb)
            return await _finish(
                reply,
                new_state="OPS_HANDOFF",
                new_pending_action=None,
                action_taken=None,
                shipment_status="OPS_HANDOFF",
                event_type="ops_handoff",
                event_detail={"reason": "abuse"},
            )

        if intent == "human":
            reply = self._render_for_customer(conversation_id, "human_handoff", lang, awb=awb)
            return await _finish(
                reply,
                new_state="OPS_HANDOFF",
                new_pending_action=None,
                action_taken=None,
                shipment_status="OPS_HANDOFF",
                event_type="ops_handoff",
                event_detail={"reason": "customer_requested_human"},
            )

        if intent == "discount_request":
            reply = self._render_for_customer(conversation_id, "no_promise", lang, awb=awb)
            return await _finish(reply, event_detail={"reason": "discount_request"})

        if intent == "off_topic":
            reply = self._render_for_customer(conversation_id, "redirect", lang, awb=awb)
            return await _finish(reply, event_detail={"reason": "off_topic"})

        # ------------------------------------------------------------------
        # Confirmation gate handling
        # ------------------------------------------------------------------
        if state == "CONFIRM_ACTION" and pending_action:
            if intent == "confirm":
                if not await self._verify_still_bot_owned(conversation_id, expected_epoch):
                    return ConversationTurnResult(
                        conversation_id=conversation_id, state=state, owner="human",
                        epoch=expected_epoch, lang=lang, script=script, messages=[], nlu=nlu_result,
                    )
                p_action: WriteAction = pending_action["action"]
                p_payload: dict[str, Any] = dict(pending_action.get("payload") or {})
                write_status, resp_data = await self._execute_write(conv, p_action, p_payload, tms_client)

                payment_link = resp_data.get("payment_link") or None
                if p_action == "reattempt":
                    reply = self._render_for_customer(
                        conversation_id, "done_reattempt", lang,
                        awb=awb, date=p_payload.get("date", ""), slot=p_payload.get("slot", ""),
                    )
                elif p_action == "address_update":
                    reply = self._render_for_customer(
                        conversation_id, "done_address", lang,
                        awb=awb, pincode=p_payload.get("pincode", ""),
                    )
                elif p_action == "prepaid":
                    reply = self._render_for_customer(
                        conversation_id, "done_prepaid", lang,
                        awb=awb, payment_link=payment_link,
                    )
                elif p_action == "rto":
                    reply = self._render_for_customer(conversation_id, "done_rto", lang, awb=awb)
                else:
                    reply = self._render_for_customer(conversation_id, "done_opt_out", lang, awb=awb)

                return await _finish(
                    reply,
                    new_state="RESOLVED",
                    new_pending_action=None,
                    new_pending_address=None,
                    action_taken=p_action,
                    write_status=write_status,
                    shipment_status=_ACTION_STATUS_MAP.get(p_action, "RESOLVED"),
                    payment_link=payment_link,
                    resolved_action=p_action,
                    resolved_at=_now_iso(),
                    event_detail={"action": p_action, "write_status": write_status},
                )

            if intent == "deny":
                reply = self._render_for_customer(conversation_id, "deny_prompt", lang, awb=awb)
                return await _finish(
                    reply,
                    new_state="AWAITING_REPLY",
                    new_pending_action=None,
                    seq_inc=1,
                    event_detail={"reason": "customer_denied_confirmation"},
                )

            # Customer may be switching choice while in CONFIRM_ACTION -> bump seq and fall through
            seq_bump = 1 if intent in ("reattempt", "address_update", "prepaid", "rto", "refuse", "not_ordered") else 0
        else:
            seq_bump = 0

        # ------------------------------------------------------------------
        # Core action intents
        # ------------------------------------------------------------------
        if intent == "not_ordered":
            if "rto" not in brand_cfg.allowed_actions:
                reply = self._render_for_customer(
                    conversation_id, "brand_action_disabled", lang,
                    brand=brand_cfg.display_name, awb=awb,
                )
                return await _finish(reply)
            staged = {"action": "rto", "payload": {"reason": "CUSTOMER_DID_NOT_ORDER"}}
            reply = self._render_for_customer(conversation_id, "confirm_not_ordered", lang, awb=awb)
            return await _finish(
                reply,
                new_state="CONFIRM_ACTION",
                new_pending_action=staged,
                seq_inc=seq_bump,
                new_low_conf=0,
                event_detail={"staged": "rto", "reason": "not_ordered"},
            )

        if intent in ("refuse", "rto"):
            if "rto" not in brand_cfg.allowed_actions:
                reply = self._render_for_customer(
                    conversation_id, "brand_action_disabled", lang,
                    brand=brand_cfg.display_name, awb=awb,
                )
                return await _finish(reply)
            staged = {"action": "rto", "payload": {"reason": "CUSTOMER_REFUSED"}}
            reply = self._render_for_customer(conversation_id, "confirm_rto", lang, awb=awb)
            return await _finish(
                reply,
                new_state="CONFIRM_ACTION",
                new_pending_action=staged,
                seq_inc=seq_bump,
                new_low_conf=0,
                event_detail={"staged": "rto", "reason": "customer_refused"},
            )

        if intent == "prepaid":
            if "prepaid" not in brand_cfg.allowed_actions:
                reply = self._render_for_customer(
                    conversation_id, "brand_action_disabled", lang,
                    brand=brand_cfg.display_name, awb=awb,
                )
                return await _finish(reply)
            staged = {"action": "prepaid", "payload": {"mode": "prepaid"}}
            reply = self._render_for_customer(conversation_id, "confirm_prepaid", lang, awb=awb)
            return await _finish(
                reply,
                new_state="CONFIRM_ACTION",
                new_pending_action=staged,
                seq_inc=seq_bump,
                new_low_conf=0,
                event_detail={"staged": "prepaid"},
            )

        # Handle reattempt (or slot follow-up)
        if intent == "reattempt" or (state == "COLLECTING_SLOT" and (nlu_result.date_text or nlu_result.day_offset is not None or slot_cand)):
            if "reattempt" not in brand_cfg.allowed_actions:
                reply = self._render_for_customer(
                    conversation_id, "brand_action_disabled", lang,
                    brand=brand_cfg.display_name, awb=awb,
                )
                return await _finish(reply)

            date_res = resolve_ist_date(
                text=nlu_result.date_text or text,
                day_offset=nlu_result.day_offset,
                base=today_ist(),
            )
            if date_res.error == "SUNDAY_NOT_ALLOWED":
                suggested = (date_res.suggested_date or next_valid_ist_date()).isoformat()
                reply = self._render_for_customer(
                    conversation_id, "sunday_rejected", lang, suggested_date=suggested,
                )
                return await _finish(
                    reply,
                    new_state="COLLECTING_SLOT",
                    new_pending_address=pending_address,
                    seq_inc=seq_bump,
                    event_detail={"reason": "sunday_rejected", "suggested": suggested},
                )
            if date_res.error == "OUT_OF_WINDOW":
                suggested = (date_res.suggested_date or next_valid_ist_date()).isoformat()
                reply = self._render_for_customer(
                    conversation_id, "date_out_of_window", lang, suggested_date=suggested,
                )
                return await _finish(
                    reply,
                    new_state="COLLECTING_SLOT",
                    seq_inc=seq_bump,
                    event_detail={"reason": "date_out_of_window", "suggested": suggested},
                )

            if not date_res.ok or not slot_cand:
                reply = self._render_for_customer(conversation_id, "ask_slot", lang)
                return await _finish(
                    reply,
                    new_state="COLLECTING_SLOT",
                    seq_inc=seq_bump,
                    new_low_conf=0,
                    event_detail={"reason": "missing_date_or_slot"},
                )

            date_iso = date_res.iso() or next_valid_ist_date().isoformat()
            staged = {
                "action": "reattempt",
                "payload": {"date": date_iso, "slot": slot_cand, "note": "customer-confirmed"},
            }
            reply = self._render_for_customer(
                conversation_id, "confirm_reattempt", lang, awb=awb, date=date_iso, slot=slot_cand,
            )
            return await _finish(
                reply,
                new_state="CONFIRM_ACTION",
                new_pending_action=staged,
                seq_inc=seq_bump,
                new_low_conf=0,
                event_detail={"staged": "reattempt", "date": date_iso, "slot": slot_cand},
            )

        # Handle address_update (or collecting address / pincode)
        if intent == "address_update" or state in ("COLLECTING_ADDRESS", "AWAITING_PINCODE"):
            if "address_update" not in brand_cfg.allowed_actions:
                reply = self._render_for_customer(
                    conversation_id, "brand_action_disabled", lang,
                    brand=brand_cfg.display_name, awb=awb,
                )
                return await _finish(reply)

            # Merge newly extracted address fields into pending_address
            merged_addr = dict(pending_address)
            if extracted_addr.get("line1"):
                merged_addr["line1"] = extracted_addr["line1"]
            elif not merged_addr.get("line1") and state != "AWAITING_PINCODE":
                # Store raw address text in vault under <NEW_ADDRESS>
                self.vault.store(conversation_id, "<NEW_ADDRESS>", "address", text)
                merged_addr["line1"] = text.strip()

            if extracted_addr.get("landmark"):
                merged_addr["landmark"] = extracted_addr["landmark"]
            elif nlu_result.landmark_present or _has_landmark_heuristic(text):
                if not merged_addr.get("landmark"):
                    merged_addr["landmark"] = text.strip()[:120]

            if extracted_addr.get("city"):
                merged_addr["city"] = extracted_addr["city"]
            elif not merged_addr.get("city"):
                merged_addr["city"] = conv.get("shipment_city") or ""

            if pincode_cand:
                merged_addr["pincode"] = pincode_cand

            pin = str(merged_addr.get("pincode") or "").strip()
            if not pin:
                reply = self._render_for_customer(conversation_id, "ask_address", lang)
                return await _finish(
                    reply,
                    new_state="COLLECTING_ADDRESS",
                    new_pending_address=merged_addr,
                    seq_inc=seq_bump,
                    new_low_conf=0,
                )

            if not re.fullmatch(r"[0-9]{6}", pin):
                merged_addr.pop("pincode", None)
                reply = self._render_for_customer(conversation_id, "invalid_pincode", lang)
                return await _finish(
                    reply,
                    new_state="AWAITING_PINCODE",
                    new_pending_address=merged_addr,
                    seq_inc=seq_bump,
                    event_detail={"reason": "invalid_pincode_format", "pincode": pin},
                )

            # Check serviceability via TMSClient (cached in SQLite)
            api_key = self.decrypt_api_key(conv["tms_api_key_enc"])
            client, should_close = self._build_client(api_key, tms_client)
            try:
                pin_info = await client.check_pincode(pin)
            except TMSClientError:
                pin_info = {"pincode": pin, "valid": True, "serviceable": True}
            finally:
                if should_close:
                    await client.aclose()

            if not pin_info.get("valid", False):
                merged_addr.pop("pincode", None)
                reply = self._render_for_customer(conversation_id, "invalid_pincode", lang)
                return await _finish(
                    reply,
                    new_state="AWAITING_PINCODE",
                    new_pending_address=merged_addr,
                    seq_inc=seq_bump,
                    event_detail={"reason": "invalid_pincode_tms", "pincode": pin},
                )

            if not pin_info.get("serviceable", False):
                merged_addr.pop("pincode", None)
                reply = self._render_for_customer(
                    conversation_id, "unserviceable_pincode", lang, pincode=pin,
                )
                return await _finish(
                    reply,
                    new_state="AWAITING_PINCODE",
                    new_pending_address=merged_addr,
                    seq_inc=seq_bump,
                    event_detail={"reason": "unserviceable_pincode", "pincode": pin},
                )

            landmark = str(merged_addr.get("landmark") or "").strip()
            if not landmark and not nlu_result.landmark_present and not _has_landmark_heuristic(text):
                reply = self._render_for_customer(conversation_id, "ask_landmark", lang)
                return await _finish(
                    reply,
                    new_state="COLLECTING_ADDRESS",
                    new_pending_address=merged_addr,
                    seq_inc=seq_bump,
                    event_detail={"reason": "missing_landmark", "pincode": pin},
                )

            if not landmark:
                landmark = "Provided landmark"
                merged_addr["landmark"] = landmark

            line1 = str(merged_addr.get("line1") or text.strip())
            city = str(merged_addr.get("city") or conv.get("shipment_city") or "")
            staged = {
                "action": "address_update",
                "payload": {
                    "line1": line1,
                    "landmark": landmark,
                    "city": city,
                    "pincode": pin,
                },
            }
            reply = self._render_for_customer(
                conversation_id, "confirm_address", lang, awb=awb, pincode=pin, landmark=landmark,
            )
            return await _finish(
                reply,
                new_state="CONFIRM_ACTION",
                new_pending_action=staged,
                new_pending_address=merged_addr,
                seq_inc=seq_bump,
                new_low_conf=0,
                event_detail={"staged": "address_update", "pincode": pin},
            )

        # Fallback: unclear / low confidence
        new_low = low_conf + 1
        if new_low >= 3:
            reply = self._render_for_customer(conversation_id, "human_handoff", lang, awb=awb)
            return await _finish(
                reply,
                new_state="OPS_HANDOFF",
                new_low_conf=new_low,
                shipment_status="OPS_HANDOFF",
                event_type="ops_handoff",
                event_detail={"reason": "repeated_low_confidence"},
            )

        reply = self._render_for_customer(conversation_id, "redirect", lang, awb=awb)
        return await _finish(reply, new_low_conf=new_low, event_detail={"reason": "unclear"})

    async def trigger_reminder(self, conversation_id: str) -> ConversationTurnResult:
        conv = await self._load_conversation(conversation_id)
        if conv is None:
            raise ValueError(f"Conversation not found: {conversation_id}")

        expected_epoch = int(conv["epoch"])
        lang: LangCode = normalize_lang(conv.get("active_lang"))  # type: ignore[assignment]
        script: ScriptCode = str(conv.get("active_script") or "latin")  # type: ignore[assignment]
        state = str(conv["state"])

        if conv["owner"] != "bot":
            return ConversationTurnResult(
                conversation_id=conversation_id,
                state=state,
                owner=str(conv["owner"]),
                epoch=expected_epoch,
                lang=lang,
                script=script,
                messages=[],
            )

        reminder_count = int(conv.get("reminder_count") or 0)
        awb = conv["awb"]
        tenant_key_hash = conv["tenant_key_hash"]

        if reminder_count == 0:
            reply = self._render_for_customer(conversation_id, "reminder", lang, awb=awb)
            committed = await self._commit_bot_turn(
                conversation_id,
                tenant_key_hash,
                awb,
                expected_epoch,
                reply,
                new_state="REMINDER_SENT",
                reminder_increment=1,
                event_type="reminder_sent",
                event_detail={"reminder_count": 1},
            )
            return ConversationTurnResult(
                conversation_id=conversation_id,
                state="REMINDER_SENT" if committed else state,
                owner="bot" if committed else "human",
                epoch=expected_epoch,
                lang=lang,
                script=script,
                messages=[{"text": reply}] if committed else [],
            )

        # Second silence -> OPS_HANDOFF (NEVER auto-RTO!)
        reply = self._render_for_customer(conversation_id, "ops_handoff", lang, awb=awb)
        committed = await self._commit_bot_turn(
            conversation_id,
            tenant_key_hash,
            awb,
            expected_epoch,
            reply,
            new_state="OPS_HANDOFF",
            shipment_status="OPS_HANDOFF",
            event_type="ops_handoff",
            event_detail={"reason": "no_reply_after_reminder"},
        )
        return ConversationTurnResult(
            conversation_id=conversation_id,
            state="OPS_HANDOFF" if committed else state,
            owner="bot" if committed else "human",
            epoch=expected_epoch,
            lang=lang,
            script=script,
            messages=[{"text": reply}] if committed else [],
        )
