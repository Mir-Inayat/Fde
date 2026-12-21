from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from app.core.config import get_settings
from app.core.db import connect_db, hash_api_key
from app.engine.state_machine import NDREngine
from app.tms.client import TMSClient, TMSClientError
from app.tms.poller import ingest_webhook_event

router = APIRouter(tags=["chat"])


class SandboxNDRRequest(BaseModel):
    reason_code: str = "CUSTOMER_NOT_REACHABLE"
    language: str = "en"
    customer_name: str = "Asha Nair"
    channel: str = "web_chat"


class ChatStartRequest(BaseModel):
    awb: str
    tms_api_key: Optional[str] = None
    channel: str = "web_chat"


class ChatMessageRequest(BaseModel):
    text: str


@router.get("/api/chat/awbs")
async def list_chat_awbs(limit: int = Query(default=25, ge=1, le=200)) -> dict[str, Any]:
    conn = await connect_db()
    try:
        cur = await conn.execute(
            """
            SELECT awb, ndr_id, brand, reason_code, status, payment_mode, cod_amount,
                   preferred_language, pincode, city, updated_at
            FROM shipments
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (limit,),
        )
        rows = [dict(r) for r in await cur.fetchall()]
    finally:
        await conn.close()
    return {"items": rows, "count": len(rows)}


@router.post("/api/chat/sandbox-ndr")
async def create_sandbox_ndr_and_start(body: SandboxNDRRequest) -> dict[str, Any]:
    settings = get_settings()
    if not settings.TMS_API_KEY:
        raise HTTPException(status_code=400, detail="TMS_API_KEY is not configured in .env")

    client = TMSClient(base_url=settings.TMS_BASE_URL, api_key=settings.TMS_API_KEY)
    try:
        created = await client.create_sandbox_ndr(
            reason_code=body.reason_code,
            language=body.language,
            customer_name=body.customer_name,
        )
    except TMSClientError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        await client.aclose()

    awb = created.get("awb") or (created.get("shipment") or {}).get("awb")
    if not awb:
        raise HTTPException(status_code=502, detail="Sandbox TMS did not return an AWB")

    engine = NDREngine()
    try:
        turn = await engine.start_conversation(
            awb=awb,
            tms_api_key=settings.TMS_API_KEY,
            channel=body.channel,
        )
    except TMSClientError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return {
        "awb": awb,
        "sandbox": created,
        **turn.model_dump(),
    }


@router.post("/api/chat/conversations")
async def start_chat_conversation(body: ChatStartRequest) -> dict[str, Any]:
    settings = get_settings()
    api_key = body.tms_api_key or settings.TMS_API_KEY
    if not api_key:
        raise HTTPException(status_code=400, detail="tms_api_key is required")

    engine = NDREngine()
    try:
        turn = await engine.start_conversation(
            awb=body.awb,
            tms_api_key=api_key,
            channel=body.channel,
        )
    except TMSClientError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return turn.model_dump()


@router.post("/api/chat/conversations/{conversation_id}/messages")
async def send_chat_message(conversation_id: str, body: ChatMessageRequest) -> dict[str, Any]:
    engine = NDREngine()
    try:
        turn = await engine.handle_customer_message(conversation_id=conversation_id, text=body.text)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TMSClientError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    payload = turn.model_dump()
    if not payload.get("masked_text"):
        conn = await connect_db()
        try:
            cur = await conn.execute(
                "SELECT masked_text FROM messages WHERE conversation_id = ? AND role = 'customer' ORDER BY id DESC LIMIT 1",
                (conversation_id,),
            )
            row = await cur.fetchone()
            if row and row["masked_text"]:
                payload["masked_text"] = row["masked_text"]
        finally:
            await conn.close()
    return payload


@router.post("/api/webhooks/tms")
async def receive_tms_webhook(payload: dict[str, Any]) -> dict[str, Any]:
    settings = get_settings()
    tenant_hash = hash_api_key(settings.TMS_API_KEY or "default")
    try:
        result = await ingest_webhook_event(tenant_hash, payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "ingested": result}
