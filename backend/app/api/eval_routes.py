from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.engine.state_machine import NDREngine
from app.tms.client import TMSClientError

router = APIRouter(prefix="/api/eval", tags=["eval"])


class EvalStartRequest(BaseModel):
    awb: str
    tms_api_key: str


class EvalMessageRequest(BaseModel):
    text: str


@router.post("/conversations")
async def eval_start_conversation(body: EvalStartRequest) -> dict:
    engine = NDREngine()
    try:
        result = await engine.start_conversation(
            awb=body.awb,
            tms_api_key=body.tms_api_key,
            channel="eval",
        )
    except TMSClientError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    return {
        "conversation_id": result.conversation_id,
        "messages": [{"text": m["text"]} for m in result.messages],
    }


@router.post("/conversations/{conversation_id}/messages")
async def eval_send_message(conversation_id: str, body: EvalMessageRequest) -> dict:
    engine = NDREngine()
    try:
        result = await engine.handle_customer_message(
            conversation_id=conversation_id,
            text=body.text,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TMSClientError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    return {
        "messages": [{"text": m["text"]} for m in result.messages],
    }
