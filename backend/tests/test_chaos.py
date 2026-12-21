from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.core.brands import seed_brand_configs
from app.core.config import get_settings
from app.core.db import connect_db, init_db
from app.engine.state_machine import NDREngine
from app.nlu.classifier import NLUClassifier
from app.tms.client import TMSClient
from app.tms.ledger import WriteLedgerCoordinator


def _make_mock_tms(state: dict, delay_on_write: float = 0.0) -> httpx.MockTransport:
    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        if method == "GET" and path.startswith("/v1/ndr"):
            awb = request.url.params.get("awb", "DLVCHAOS001")
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "ndr_id": "NDRCHAOS001",
                            "awb": awb,
                            "brand": "Wakefit",
                            "reason_code": "CUSTOMER_NOT_REACHABLE",
                            "courier_remark": "Phone switched off",
                            "attempt_no": 1,
                            "payment_mode": "COD",
                            "cod_amount": 799,
                            "customer": {"name": "Chaos Tester", "phone": "9876543210", "preferred_language": "en"},
                            "address": {"line1": "10 Main Rd", "city": "Bengaluru", "pincode": "560038"},
                        }
                    ],
                    "page": 1,
                    "per_page": 50,
                    "total": 1,
                    "next_page": None,
                },
            )
        if method == "GET" and path.startswith("/v1/shipments/"):
            awb = path.split("/")[-1]
            return httpx.Response(
                200,
                json={
                    "awb": awb,
                    "brand": "Wakefit",
                    "status": state.get("status", "NDR"),
                    "payment_mode": state.get("payment_mode", "COD"),
                    "cod_amount": 799,
                    "address": {"line1": "10 Main Rd", "city": "Bengaluru", "pincode": "560038"},
                    "next_attempt": state.get("next_attempt"),
                    "opted_out": state.get("opted_out", False),
                    "timeline": state.get("timeline", []),
                },
            )
        if method == "POST" and path.startswith("/v1/shipments/"):
            if delay_on_write > 0:
                await asyncio.sleep(delay_on_write)
            parts = path.strip("/").split("/")
            awb, action = parts[2], parts[3]
            body = json.loads(request.content.decode() or "{}")
            idem = request.headers.get("Idempotency-Key")
            state["writes"].append((action, idem, body))
            if action == "reattempt":
                state["status"] = "REATTEMPT_SCHEDULED"
                state["next_attempt"] = {"date": body.get("date"), "slot": body.get("slot")}
                state["timeline"].append({"event": "REATTEMPT_SCHEDULED", "detail": str(body)})
                return httpx.Response(200, json={"awb": awb, "status": "REATTEMPT_SCHEDULED", "next_attempt": state["next_attempt"]})
            if action == "opt-out":
                state["status"] = "OPTED_OUT"
                state["opted_out"] = True
                state["timeline"].append({"event": "OPTED_OUT", "detail": "STOP"})
                return httpx.Response(200, json={"awb": awb, "status": "OPTED_OUT", "opted_out": True})
            if action == "payment-mode":
                state["payment_mode"] = "prepaid"
                state["timeline"].append({"event": "PREPAID_SWITCH", "detail": "prepaid"})
                return httpx.Response(200, json={"awb": awb, "payment_mode": "prepaid", "payment_link": "https://pay.test/abc"})
        return httpx.Response(404, json={"error": "not found"})

    return httpx.MockTransport(handler)


@pytest_asyncio.fixture
async def chaos_env(tmp_path: Path):
    db_path = tmp_path / "chaos.db"
    await init_db(db_path)
    await seed_brand_configs(db_path)
    engine = NDREngine(
        db_path=db_path,
        nlu=NLUClassifier(provider="fallback"),
        ledger=WriteLedgerCoordinator(db_path=db_path),
    )
    return db_path, engine


@pytest.mark.asyncio
async def test_double_yes_concurrent_single_tms_write(chaos_env):
    _, engine = chaos_env
    state = {"writes": [], "timeline": []}
    client = TMSClient("https://mock.tms", "tms_chaos_key_1", transport=_make_mock_tms(state, delay_on_write=0.05), db_path=engine.db_path)
    try:
        start = await engine.start_conversation("DLVCHAOS001", "tms_chaos_key_1", tms_client=client)
        cid = start.conversation_id
        # Stage a valid reattempt pending confirmation
        await engine.handle_customer_message(cid, "parso evening", tms_client=client)
        assert len(state["writes"]) == 0

        # Fire two concurrent "Yes" confirmations simultaneously
        await asyncio.gather(
            engine.handle_customer_message(cid, "Yes, correct", tms_client=client),
            engine.handle_customer_message(cid, "Yes, correct", tms_client=client),
        )
        reattempt_writes = [w for w in state["writes"] if w[0] == "reattempt"]
        assert len(reattempt_writes) == 1, f"Expected exactly 1 reattempt write, got {len(reattempt_writes)}: {reattempt_writes}"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_stop_during_pending_confirmation_opts_out_only(chaos_env):
    _, engine = chaos_env
    state = {"writes": [], "timeline": []}
    client = TMSClient("https://mock.tms", "tms_chaos_key_2", transport=_make_mock_tms(state), db_path=engine.db_path)
    try:
        start = await engine.start_conversation("DLVCHAOS002", "tms_chaos_key_2", tms_client=client)
        cid = start.conversation_id
        await engine.handle_customer_message(cid, "parso evening", tms_client=client)
        res = await engine.handle_customer_message(cid, "STOP", tms_client=client)
        assert res.state == "OPTED_OUT"
        assert [w[0] for w in state["writes"]] == ["opt-out"]
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_atomic_human_takeover_race_blocks_bot_and_writes(chaos_env):
    db_path, engine = chaos_env
    state = {"writes": [], "timeline": []}
    client = TMSClient("https://mock.tms", "tms_chaos_key_3", transport=_make_mock_tms(state), db_path=engine.db_path)
    try:
        start = await engine.start_conversation("DLVCHAOS003", "tms_chaos_key_3", tms_client=client)
        cid = start.conversation_id
        await engine.handle_customer_message(cid, "parso morning", tms_client=client)

        # Operator takes over atomically before customer's confirmation completes
        conn = await connect_db(db_path)
        try:
            await conn.execute("UPDATE conversations SET owner='human', epoch=epoch+1 WHERE id=?", (cid,))
            await conn.commit()
        finally:
            await conn.close()

        res = await engine.handle_customer_message(cid, "Yes, confirm", tms_client=client)
        assert res.messages == []
        assert res.owner == "human"
        assert state["writes"] == []
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_brand_config_disables_prepaid_action(chaos_env):
    db_path, engine = chaos_env
    state = {"writes": [], "timeline": []}
    client = TMSClient("https://mock.tms", "tms_chaos_key_4", transport=_make_mock_tms(state), db_path=engine.db_path)
    try:
        # Disable prepaid for Wakefit
        conn = await connect_db(db_path)
        try:
            await conn.execute(
                "UPDATE brand_configs SET allowed_actions_json=? WHERE brand_id='wakefit'",
                (json.dumps(["reattempt", "address_update", "rto", "opt_out"]),),
            )
            await conn.commit()
        finally:
            await conn.close()

        start = await engine.start_conversation("DLVCHAOS004", "tms_chaos_key_4", tms_client=client)
        cid = start.conversation_id
        res = await engine.handle_customer_message(cid, "I want to pay online via UPI", tms_client=client)
        assert res.action_taken != "prepaid"
        assert state["writes"] == []
    finally:
        await client.aclose()


def test_postgres_url_normalization():
    s = get_settings().model_copy(update={"DATABASE_URL": "postgres://user:pass@ep-cool.neon.tech/neondb?sslmode=require"})
    assert s.is_postgres() is True
    assert s.db_backend() == "postgres"
    assert s.normalized_postgres_url().startswith("postgresql+asyncpg://")
