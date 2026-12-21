from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.engine.state_machine import NDREngine
from app.tms.client import TMSClientError

router = APIRouter(prefix="/api/voice", tags=["voice"])


class VoiceTurnRequest(BaseModel):
    transcript: str
    lang: Optional[str] = None


@router.post("/conversations/{conversation_id}/turn")
async def voice_turn(conversation_id: str, body: VoiceTurnRequest) -> dict:
    """Process a voice STT transcript through the exact same NDREngine state machine."""
    engine = NDREngine()
    try:
        result = await engine.handle_customer_message(
            conversation_id=conversation_id,
            text=body.transcript,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TMSClientError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return {
        "conversation_id": result.conversation_id,
        "state": result.state,
        "lang": result.lang,
        "script": result.script,
        "messages": result.messages,
        "action_taken": result.action_taken,
        "write_status": result.write_status,
    }
