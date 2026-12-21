from __future__ import annotations

import datetime as dt
import json
import statistics
from typing import Any, Optional

import yaml
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.core.db import connect_db
from app.core.schemas import LangCode, WriteAction
from app.engine.state_machine import NDREngine
from app.tms.client import TMSClient
from app.tms.ledger import WriteLedgerCoordinator

router = APIRouter(prefix="/api/ops", tags=["ops"])


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


class HumanReplyRequest(BaseModel):
    text: str


class BrandUpdateRequest(BaseModel):
    display_name: Optional[str] = None
    tone: Optional[str] = None
    allowed_actions: Optional[list[WriteAction]] = None
    languages: Optional[list[LangCode]] = None
    default_language: Optional[LangCode] = None


@router.get("/conversations")
async def list_conversations(
    status: Optional[str] = Query(default=None),
    reason_code: Optional[str] = Query(default=None),
    brand: Optional[str] = Query(default=None),
    lang: Optional[str] = Query(default=None),
    owner: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []

    if status:
        clauses.append("(c.state = ? OR s.status = ?)")
        params.extend([status, status])
    if reason_code:
        clauses.append("s.reason_code = ?")
        params.append(reason_code)
    if brand:
        clauses.append("LOWER(s.brand) = LOWER(?)")
        params.append(brand)
    if lang:
        clauses.append("c.active_lang = ?")
        params.append(lang)
    if owner:
        clauses.append("c.owner = ?")
        params.append(owner)
    if search:
        like = f"%{search.strip()}%"
        clauses.append("(c.awb LIKE ? OR s.brand LIKE ? OR s.pincode LIKE ? OR c.id LIKE ?)")
        params.extend([like, like, like, like])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    conn = await connect_db()
    try:
        cur = await conn.execute(
            f"""
            SELECT c.id, c.awb, c.channel, c.state, c.owner, c.epoch,
                   c.active_lang, c.active_script, c.reminder_count, c.seq,
                   c.resolved_action, c.resolved_at, c.tokens_in, c.tokens_out, c.cost_inr,
                   c.created_at, c.updated_at,
                   s.brand, s.reason_code, s.attempt_no, s.status AS shipment_status,
                   s.payment_mode, s.cod_amount, s.pincode, s.city, s.opted_out,
                   (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count,
                   (SELECT w.status FROM write_ledger w WHERE w.tenant_key_hash = c.tenant_key_hash AND w.awb = c.awb ORDER BY w.updated_at DESC LIMIT 1) AS last_write_status
            FROM conversations c
            JOIN shipments s
              ON c.tenant_key_hash = s.tenant_key_hash AND c.awb = s.awb
            {where_sql}
            ORDER BY c.updated_at DESC
            LIMIT ?
            """,
            (*params, limit),
        )
        rows = [dict(r) for r in await cur.fetchall()]
    finally:
        await conn.close()
    return {"items": rows, "count": len(rows)}


@router.get("/conversations/{conversation_id}")
async def get_conversation_detail(conversation_id: str) -> dict[str, Any]:
    conn = await connect_db()
    try:
        cur = await conn.execute(
            """
            SELECT c.id, c.tenant_key_hash, c.awb, c.channel, c.state, c.owner, c.epoch,
                   c.active_lang, c.active_script, c.reminder_count, c.seq,
                   c.pending_action_json, c.pending_address_json, c.low_confidence_count,
                   c.resolved_action, c.resolved_at, c.tokens_in, c.tokens_out, c.cost_inr,
                   c.created_at, c.updated_at,
                   s.ndr_id, s.brand, s.reason_code, s.courier_remark, s.attempt_no,
                   s.status AS shipment_status, s.payment_mode, s.cod_amount, s.pincode,
                   s.city, s.payment_link, s.opted_out
            FROM conversations c
            JOIN shipments s
              ON c.tenant_key_hash = s.tenant_key_hash AND c.awb = s.awb
            WHERE c.id = ?
            """,
            (conversation_id,),
        )
        conv_row = await cur.fetchone()
        if conv_row is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
        conv = dict(conv_row)

        m_cur = await conn.execute(
            """
            SELECT id, role, text, masked_text, nlu_json, epoch_at_write, latency_ms, created_at
            FROM messages
            WHERE conversation_id = ?
            ORDER BY id ASC
            """,
            (conversation_id,),
        )
        messages = []
        for r in await m_cur.fetchall():
            item = dict(r)
            if item.get("nlu_json"):
                try:
                    item["nlu"] = json.loads(item["nlu_json"])
                except json.JSONDecodeError:
                    item["nlu"] = None
            messages.append(item)

        e_cur = await conn.execute(
            """
            SELECT id, event_type, detail_json, created_at
            FROM shipment_events
            WHERE tenant_key_hash = ? AND awb = ?
            ORDER BY id ASC
            """,
            (conv["tenant_key_hash"], conv["awb"]),
        )
        timeline = []
        for r in await e_cur.fetchall():
            ev = dict(r)
            try:
                ev["detail"] = json.loads(ev["detail_json"]) if ev.get("detail_json") else {}
            except json.JSONDecodeError:
                ev["detail"] = {}
            timeline.append(ev)

        w_cur = await conn.execute(
            """
            SELECT idempotency_key, awb, attempt_no, seq, action, canonical_payload,
                   status, http_status, attempts, response_json, last_error, created_at, updated_at
            FROM write_ledger
            WHERE tenant_key_hash = ? AND awb = ?
            ORDER BY created_at DESC
            """,
            (conv["tenant_key_hash"], conv["awb"]),
        )
        writes = [dict(r) for r in await w_cur.fetchall()]
    finally:
        await conn.close()

    return {
        "conversation": conv,
        "messages": messages,
        "timeline": timeline,
        "write_ledger": writes,
    }


@router.post("/conversations/{conversation_id}/takeover")
async def takeover_conversation(conversation_id: str) -> dict[str, Any]:
    now = _now_iso()
    conn = await connect_db()
    try:
        await conn.execute("BEGIN IMMEDIATE")
        cur = await conn.execute(
            "SELECT tenant_key_hash, awb, owner, epoch, state FROM conversations WHERE id = ?",
            (conversation_id,),
        )
        row = await cur.fetchone()
        if row is None:
            await conn.execute("ROLLBACK")
            raise HTTPException(status_code=404, detail="Conversation not found")

        new_epoch = int(row["epoch"]) + 1
        await conn.execute(
            "UPDATE conversations SET owner = 'human', epoch = ?, state = 'HUMAN_OWNED', updated_at = ? WHERE id = ?",
            (new_epoch, now, conversation_id),
        )
        await conn.execute(
            """
            INSERT INTO shipment_events (tenant_key_hash, awb, event_type, detail_json, created_at)
            VALUES (?, ?, 'takeover', ?, ?)
            """,
            (
                row["tenant_key_hash"],
                row["awb"],
                json.dumps({"from_owner": row["owner"], "to_owner": "human", "epoch": new_epoch}),
                now,
            ),
        )
        await conn.commit()
    except HTTPException:
        raise
    except Exception:
        await conn.execute("ROLLBACK")
        raise
    finally:
        await conn.close()

    return {"conversation_id": conversation_id, "owner": "human", "epoch": new_epoch, "state": "HUMAN_OWNED"}


@router.post("/conversations/{conversation_id}/release")
async def release_conversation(conversation_id: str) -> dict[str, Any]:
    now = _now_iso()
    conn = await connect_db()
    try:
        await conn.execute("BEGIN IMMEDIATE")
        cur = await conn.execute(
            "SELECT tenant_key_hash, awb, owner, epoch FROM conversations WHERE id = ?",
            (conversation_id,),
        )
        row = await cur.fetchone()
        if row is None:
            await conn.execute("ROLLBACK")
            raise HTTPException(status_code=404, detail="Conversation not found")

        new_epoch = int(row["epoch"]) + 1
        await conn.execute(
            "UPDATE conversations SET owner = 'bot', epoch = ?, state = 'AWAITING_REPLY', updated_at = ? WHERE id = ?",
            (new_epoch, now, conversation_id),
        )
        await conn.execute(
            """
            INSERT INTO shipment_events (tenant_key_hash, awb, event_type, detail_json, created_at)
            VALUES (?, ?, 'state_transition', ?, ?)
            """,
            (
                row["tenant_key_hash"],
                row["awb"],
                json.dumps({"from_owner": row["owner"], "to_owner": "bot", "epoch": new_epoch, "to": "AWAITING_REPLY"}),
                now,
            ),
        )
        await conn.commit()
    except HTTPException:
        raise
    except Exception:
        await conn.execute("ROLLBACK")
        raise
    finally:
        await conn.close()

    return {"conversation_id": conversation_id, "owner": "bot", "epoch": new_epoch, "state": "AWAITING_REPLY"}


@router.post("/conversations/{conversation_id}/reply")
async def human_operator_reply(conversation_id: str, body: HumanReplyRequest) -> dict[str, Any]:
    now = _now_iso()
    conn = await connect_db()
    try:
        cur = await conn.execute(
            "SELECT epoch, owner FROM conversations WHERE id = ?",
            (conversation_id,),
        )
        row = await cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
        await conn.execute(
            """
            INSERT INTO messages (conversation_id, role, text, epoch_at_write, created_at)
            VALUES (?, 'human_ops', ?, ?, ?)
            """,
            (conversation_id, body.text, int(row["epoch"]), now),
        )
        await conn.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (now, conversation_id),
        )
        await conn.commit()
    finally:
        await conn.close()

    return {"conversation_id": conversation_id, "role": "human_ops", "text": body.text}


@router.post("/conversations/{conversation_id}/reminder")
async def ops_trigger_reminder(conversation_id: str) -> dict[str, Any]:
    engine = NDREngine()
    try:
        result = await engine.trigger_reminder(conversation_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return result.model_dump()


@router.post("/ledger/{idempotency_key}/reconcile")
async def ops_reconcile_ledger(idempotency_key: str) -> dict[str, Any]:
    conn = await connect_db()
    try:
        cur = await conn.execute(
            "SELECT * FROM write_ledger WHERE idempotency_key = ?",
            (idempotency_key,),
        )
        row = await cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Ledger entry not found")
        entry = dict(row)

        c_cur = await conn.execute(
            "SELECT tms_api_key_enc FROM conversations WHERE tenant_key_hash = ? AND awb = ? ORDER BY updated_at DESC LIMIT 1",
            (entry["tenant_key_hash"], entry["awb"]),
        )
        c_row = await c_cur.fetchone()
    finally:
        await conn.close()

    engine = NDREngine()
    settings = get_settings()
    api_key = engine.decrypt_api_key(c_row["tms_api_key_enc"]) if c_row else settings.TMS_API_KEY
    client = TMSClient(base_url=settings.TMS_BASE_URL, api_key=api_key)
    coordinator = WriteLedgerCoordinator()
    try:
        result = await coordinator.reconcile_one(client, idempotency_key)
    finally:
        await client.aclose()
    return result


@router.get("/metrics")
async def get_ops_metrics() -> dict[str, Any]:
    settings = get_settings()
    avg_rto_cost = float(settings.AVG_RTO_COST_INR)
    conn = await connect_db()
    try:
        cur = await conn.execute(
            """
            SELECT c.id, c.state, c.active_lang, c.resolved_action, c.resolved_at,
                   c.cost_inr, c.created_at, s.reason_code
            FROM conversations c
            JOIN shipments s
              ON c.tenant_key_hash = s.tenant_key_hash AND c.awb = s.awb
            """
        )
        convs = [dict(r) for r in await cur.fetchall()]

        w_cur = await conn.execute(
            "SELECT COUNT(*) AS cnt FROM write_ledger WHERE status = 'UNKNOWN'"
        )
        unknown_writes = int((await w_cur.fetchone())["cnt"])
    finally:
        await conn.close()

    contacted = len(convs)
    resolved_rows = [c for c in convs if c["state"] == "RESOLVED"]
    resolved = len(resolved_rows)
    rescued_rows = [c for c in resolved_rows if c["resolved_action"] in ("reattempt", "address_update", "prepaid")]
    opted_out = sum(1 for c in convs if c["state"] == "OPTED_OUT")
    rescue_pending_pct = round(((contacted - resolved) / contacted) * 100.0, 1) if contacted else 0.0

    resolve_secs: list[float] = []
    for c in resolved_rows:
        if c.get("created_at") and c.get("resolved_at"):
            try:
                t1 = dt.datetime.fromisoformat(c["created_at"])
                t2 = dt.datetime.fromisoformat(c["resolved_at"])
                diff = (t2 - t1).total_seconds()
                if diff >= 0:
                    resolve_secs.append(diff)
            except ValueError:
                pass
    median_resolve_sec = round(statistics.median(resolve_secs), 1) if resolve_secs else 0.0

    total_cost_inr = sum(float(c.get("cost_inr") or 0.0) for c in convs)
    rescued_count = len(rescued_rows)
    cost_per_rescued_inr = round(total_cost_inr / rescued_count, 4) if rescued_count else 0.0
    total_saved_inr = round((rescued_count * avg_rto_cost) - total_cost_inr, 2)

    by_reason: dict[str, dict[str, int]] = {}
    by_language: dict[str, dict[str, int]] = {}
    for c in convs:
        rc = c.get("reason_code") or "UNKNOWN"
        by_reason.setdefault(rc, {"contacted": 0, "resolved": 0})
        by_reason[rc]["contacted"] += 1
        if c["state"] == "RESOLVED":
            by_reason[rc]["resolved"] += 1

        lg = c.get("active_lang") or "en"
        by_language.setdefault(lg, {"contacted": 0, "resolved": 0})
        by_language[lg]["contacted"] += 1
        if c["state"] == "RESOLVED":
            by_language[lg]["resolved"] += 1

    return {
        "contacted": contacted,
        "resolved": resolved,
        "rescue_pending_pct": rescue_pending_pct,
        "median_resolve_sec": median_resolve_sec,
        "opted_out": opted_out,
        "unknown_writes": unknown_writes,
        "cost_per_rescued_inr": cost_per_rescued_inr,
        "total_saved_inr": total_saved_inr,
        "by_reason": by_reason,
        "by_language": by_language,
    }


@router.get("/brands")
async def list_brands() -> dict[str, Any]:
    conn = await connect_db()
    try:
        cur = await conn.execute("SELECT * FROM brand_configs ORDER BY display_name ASC")
        items = []
        for r in await cur.fetchall():
            items.append(
                {
                    "brand_id": r["brand_id"],
                    "display_name": r["display_name"],
                    "tone": r["tone"],
                    "allowed_actions": json.loads(r["allowed_actions_json"]),
                    "languages": json.loads(r["languages_json"]),
                    "default_language": r["default_language"],
                    "updated_at": r["updated_at"],
                }
            )
    finally:
        await conn.close()
    return {"items": items}


@router.put("/brands/{brand_id}")
async def update_brand(brand_id: str, body: BrandUpdateRequest) -> dict[str, Any]:
    now = _now_iso()
    conn = await connect_db()
    try:
        cur = await conn.execute("SELECT * FROM brand_configs WHERE brand_id = ?", (brand_id,))
        row = await cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Brand not found")

        display_name = body.display_name or row["display_name"]
        tone = body.tone or row["tone"]
        allowed_actions = body.allowed_actions if body.allowed_actions is not None else json.loads(row["allowed_actions_json"])
        languages = body.languages if body.languages is not None else json.loads(row["languages_json"])
        default_language = body.default_language or row["default_language"]

        yaml_snap = yaml.safe_dump(
            {
                "brand_id": brand_id,
                "display_name": display_name,
                "tone": tone,
                "allowed_actions": allowed_actions,
                "languages": languages,
                "default_language": default_language,
            },
            sort_keys=False,
        )
        await conn.execute(
            """
            UPDATE brand_configs
            SET display_name = ?, tone = ?, allowed_actions_json = ?, languages_json = ?,
                default_language = ?, config_yaml = ?, updated_at = ?
            WHERE brand_id = ?
            """,
            (
                display_name,
                tone,
                json.dumps(allowed_actions),
                json.dumps(languages),
                default_language,
                yaml_snap,
                now,
                brand_id,
            ),
        )
        await conn.commit()
    finally:
        await conn.close()

    return {
        "brand_id": brand_id,
        "display_name": display_name,
        "tone": tone,
        "allowed_actions": allowed_actions,
        "languages": languages,
        "default_language": default_language,
        "updated_at": now,
    }


@router.get("/eval-results")
async def get_eval_results() -> dict[str, Any]:
    path = get_settings().project_root() / "eval" / "results.json"
    if not path.exists():
        return {"available": False, "results": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {"available": True, "results": data}
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=500, detail=f"Invalid eval/results.json: {exc}") from exc
