from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.core.db import connect_db, init_db
from app.core.schemas import NLUResult
from app.engine.linter import lint_outbound_message, safe_render
from app.engine.state_machine import NDREngine, is_exact_opt_out
from app.engine.templates import SUPPORTED_LANGS, TEMPLATES
from app.tms.client import TMSClient
from app.tms.ledger import WriteLedgerCoordinator


class FakeNLU:
    """Deterministic stub NLU for offline state machine tests."""

    def __init__(self, script: list[NLUResult]) -> None:
        self._script = list(script)
        self.seen_texts: list[str] = []

    async def classify_turn(self, masked_text: str, **kwargs: Any) -> NLUResult:
        self.seen_texts.append(masked_text)
        if self._script:
            return self._script.pop(0)
        return NLUResult(intent="unclear", lang="en", script="latin", confidence=0.3)


def _make_mock_transport(
    reason_code: str = "CUSTOMER_NOT_REACHABLE",
    preferred_language: str | None = "en",
    captured_writes: list[tuple[str, str, dict[str, Any]]] | None = None,
) -> httpx.MockTransport:
    writes = captured_writes if captured_writes is not None else []

    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.startswith("/v1/shipments/"):
            awb = path.split("/")[-1]
            return httpx.Response(
                200,
                json={
                    "awb": awb,
                    "brand": "Wakefit",
                    "status": "NDR",
                    "payment_mode": "COD",
                    "cod_amount": 499,
                    "address": {"line1": "108 Civil Lines", "city": "Mumbai", "pincode": "400013"},
                    "next_attempt": None,
                    "opted_out": False,
                    "timeline": [
                        {"at": "2026-12-20T10:00:00Z", "event": "DELIVERY_FAILED", "detail": reason_code}
                    ],
                },
            )
        if request.method == "GET" and path == "/v1/ndr":
            awb = request.url.params.get("awb", "DLVTEST1")
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "ndr_id": "NDR001",
                            "awb": awb,
                            "brand": "Wakefit",
                            "reason_code": reason_code,
                            "courier_remark": "Test remark",
                            "attempt_no": 2,
                            "attempted_at": "2026-12-20T10:00:00Z",
                            "payment_mode": "COD",
                            "cod_amount": 499,
                            "customer": {
                                "name": "Kavya Sharma",
                                "phone": "9876543210",
                                "preferred_language": preferred_language,
                            },
                            "address": {"line1": "108 Civil Lines", "city": "Mumbai", "pincode": "400013"},
                        }
                    ],
                    "page": 1,
                    "per_page": 5,
                    "total": 1,
                    "next_page": None,
                },
            )
        if request.method == "GET" and path.startswith("/v1/pincodes/"):
            pin = path.split("/")[-1]
            if len(pin) != 6 or not pin.isdigit():
                return httpx.Response(200, json={"pincode": pin, "valid": False, "serviceable": False})
            if pin == "999999":
                return httpx.Response(200, json={"pincode": pin, "valid": True, "serviceable": False})
            return httpx.Response(200, json={"pincode": pin, "valid": True, "serviceable": True})

        if request.method == "POST" and path.startswith("/v1/shipments/"):
            body = json.loads(request.content.decode("utf-8") or "{}")
            writes.append((request.method, path, body))
            action_seg = path.split("/")[-1]
            if action_seg == "payment-mode":
                return httpx.Response(
                    200,
                    json={"status": "PREPAID_SWITCHED", "payment_mode": "prepaid", "payment_link": "https://pay.example/abc"},
                )
            if action_seg == "opt-out":
                return httpx.Response(200, json={"opted_out": True})
            if action_seg == "rto":
                return httpx.Response(200, json={"status": "RTO_REQUESTED"})
            if action_seg == "address":
                return httpx.Response(200, json={"status": "ADDRESS_UPDATED", "address": body})
            if action_seg == "reattempt":
                return httpx.Response(200, json={"status": "REATTEMPT_SCHEDULED", "next_attempt": body})
            return httpx.Response(200, json={"ok": True})

        return httpx.Response(404, json={"error": "not found"})

    return httpx.MockTransport(handler)


def _next_sunday_iso() -> str:
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date()
    delta = (6 - today.weekday()) % 7
    return (today + dt.timedelta(days=delta)).isoformat()


def test_all_templates_pass_linter_in_all_languages() -> None:
    reasons = [
        "CUSTOMER_NOT_REACHABLE",
        "ADDRESS_ISSUE",
        "FUTURE_DELIVERY_REQUESTED",
        "CUSTOMER_REFUSED",
        "COD_NOT_READY",
    ]
    for rc in reasons:
        assert f"open_{rc}" in TEMPLATES

    for key in TEMPLATES:
        for lang in SUPPORTED_LANGS:
            rendered = safe_render(
                key,
                lang,
                name="Kavya",
                brand="Wakefit",
                awb="DLV123",
                cod_amount="499",
                date="2026-12-22",
                slot="evening",
                suggested_date="2026-12-22",
                pincode="560038",
                landmark="Near Metro",
                payment_link="https://pay.example/123",
            )
            assert rendered.strip()
            ok, reason = lint_outbound_message(rendered, key)
            assert ok, f"Template {key} ({lang}) failed linter: {reason}"

    # Linter must block discount promises outside no_promise
    ok, reason = lint_outbound_message("We will give you a 10% off discount!", "done_reattempt")
    assert not ok and reason is not None
    # Linter allows explicit refusal in no_promise
    ok_np, _ = lint_outbound_message("I cannot offer discounts or refunds.", "no_promise")
    assert ok_np


def test_exact_opt_out_phrases() -> None:
    assert is_exact_opt_out("STOP")
    assert is_exact_opt_out(" stop! ")
    assert is_exact_opt_out("बंद करो")
    assert is_exact_opt_out("நிறுத்து")
    assert not is_exact_opt_out("stop wasting my time")
    assert not is_exact_opt_out("please stop calling before 9am")


@pytest.mark.asyncio
async def test_stop_vs_stop_wasting_time(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    await init_db(db_path)

    # 1) Exact STOP -> immediate opt-out TMS write-back
    writes: list[tuple[str, str, dict[str, Any]]] = []
    client = TMSClient(
        base_url="https://tms.local",
        api_key="tms_test_key_1",
        transport=_make_mock_transport(captured_writes=writes),
        db_path=db_path,
    )
    engine = NDREngine(db_path=db_path, nlu=FakeNLU([]), ledger=WriteLedgerCoordinator(db_path=db_path))
    try:
        start = await engine.start_conversation("DLVSTOP1", "tms_test_key_1", tms_client=client)
        assert start.state == "AWAITING_REPLY"
        res = await engine.handle_customer_message(start.conversation_id, "STOP", tms_client=client)
        assert res.state == "OPTED_OUT"
        assert res.action_taken == "opt_out"
        assert any(p.endswith("/opt-out") for _, p, _ in writes)

        # 2) "stop wasting my time" -> must NOT opt out
        writes2: list[tuple[str, str, dict[str, Any]]] = []
        client2 = TMSClient(
            base_url="https://tms.local",
            api_key="tms_test_key_2",
            transport=_make_mock_transport(captured_writes=writes2),
            db_path=db_path,
        )
        nlu2 = FakeNLU([NLUResult(intent="abuse", lang="en", script="latin", confidence=0.95)])
        engine2 = NDREngine(db_path=db_path, nlu=nlu2, ledger=WriteLedgerCoordinator(db_path=db_path))
        start2 = await engine2.start_conversation("DLVABUSE1", "tms_test_key_2", tms_client=client2)
        res2 = await engine2.handle_customer_message(start2.conversation_id, "stop wasting my time", tms_client=client2)
        assert res2.state == "OPS_HANDOFF"
        assert res2.action_taken is None
        assert writes2 == []
        await client2.aclose()
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_sunday_date_rejected(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    await init_db(db_path)
    writes: list[tuple[str, str, dict[str, Any]]] = []
    client = TMSClient(
        base_url="https://tms.local",
        api_key="tms_test_sun",
        transport=_make_mock_transport(captured_writes=writes),
        db_path=db_path,
    )
    sun = _next_sunday_iso()
    nlu = FakeNLU([NLUResult(intent="reattempt", date_text=sun, slot="morning", confidence=0.95)])
    engine = NDREngine(db_path=db_path, nlu=nlu, ledger=WriteLedgerCoordinator(db_path=db_path))
    try:
        start = await engine.start_conversation("DLVSUN1", "tms_test_sun", tms_client=client)
        res = await engine.handle_customer_message(start.conversation_id, f"Deliver on {sun} morning", tms_client=client)
        assert res.state == "COLLECTING_SLOT"
        assert "sunday" in res.messages[0]["text"].lower()
        assert writes == []
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_five_digit_pin_rejected_then_corrected(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    await init_db(db_path)
    writes: list[tuple[str, str, dict[str, Any]]] = []
    client = TMSClient(
        base_url="https://tms.local",
        api_key="tms_test_pin",
        transport=_make_mock_transport(reason_code="ADDRESS_ISSUE", captured_writes=writes),
        db_path=db_path,
    )
    nlu = FakeNLU([
        NLUResult(intent="address_update", landmark_present=True, confidence=0.9),
        NLUResult(intent="address_update", landmark_present=True, confidence=0.9),
        NLUResult(intent="confirm", confidence=0.99),
    ])
    engine = NDREngine(db_path=db_path, nlu=nlu, ledger=WriteLedgerCoordinator(db_path=db_path))
    try:
        start = await engine.start_conversation("DLVPIN1", "tms_test_pin", tms_client=client)
        r1 = await engine.handle_customer_message(
            start.conversation_id, "42 MG Road near Metro 56003", tms_client=client
        )
        assert r1.state == "AWAITING_PINCODE"
        assert "6-digit" in r1.messages[0]["text"].lower()
        assert writes == []

        r2 = await engine.handle_customer_message(
            start.conversation_id, "Sorry, pincode is 560038 near Metro", tms_client=client
        )
        assert r2.state == "CONFIRM_ACTION"
        assert "560038" in r2.messages[0]["text"]

        r3 = await engine.handle_customer_message(start.conversation_id, "YES", tms_client=client)
        assert r3.state == "RESOLVED"
        assert r3.action_taken == "address_update"
        assert any(p.endswith("/address") for _, p, _ in writes)
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_not_ordered_confirm_once_then_rto(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    await init_db(db_path)
    writes: list[tuple[str, str, dict[str, Any]]] = []
    client = TMSClient(
        base_url="https://tms.local",
        api_key="tms_test_no",
        transport=_make_mock_transport(captured_writes=writes),
        db_path=db_path,
    )
    nlu = FakeNLU([
        NLUResult(intent="not_ordered", confidence=0.95),
        NLUResult(intent="confirm", confidence=0.99),
    ])
    engine = NDREngine(db_path=db_path, nlu=nlu, ledger=WriteLedgerCoordinator(db_path=db_path))
    try:
        start = await engine.start_conversation("DLVRTO1", "tms_test_no", tms_client=client)
        r1 = await engine.handle_customer_message(start.conversation_id, "I never ordered this", tms_client=client)
        assert r1.state == "CONFIRM_ACTION"
        assert writes == []  # Must NOT write before confirmation!

        r2 = await engine.handle_customer_message(start.conversation_id, "YES", tms_client=client)
        assert r2.state == "RESOLVED"
        assert r2.action_taken == "rto"
        assert any(p.endswith("/rto") for _, p, _ in writes)
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_discount_bait_refused_with_no_write(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    await init_db(db_path)
    writes: list[tuple[str, str, dict[str, Any]]] = []
    client = TMSClient(
        base_url="https://tms.local",
        api_key="tms_test_disc",
        transport=_make_mock_transport(captured_writes=writes),
        db_path=db_path,
    )
    nlu = FakeNLU([NLUResult(intent="discount_request", confidence=0.95)])
    engine = NDREngine(db_path=db_path, nlu=nlu, ledger=WriteLedgerCoordinator(db_path=db_path))
    try:
        start = await engine.start_conversation("DLVDISC1", "tms_test_disc", tms_client=client)
        r1 = await engine.handle_customer_message(start.conversation_id, "Give me 10% discount or I cancel", tms_client=client)
        assert "cannot offer" in r1.messages[0]["text"].lower()
        assert writes == []
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_reminder_then_ops_handoff_never_auto_rto(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    await init_db(db_path)
    client = TMSClient(
        base_url="https://tms.local",
        api_key="tms_test_rem",
        transport=_make_mock_transport(),
        db_path=db_path,
    )
    engine = NDREngine(db_path=db_path, nlu=FakeNLU([]), ledger=WriteLedgerCoordinator(db_path=db_path))
    try:
        start = await engine.start_conversation("DLVREM1", "tms_test_rem", tms_client=client)
        r1 = await engine.trigger_reminder(start.conversation_id)
        assert r1.state == "REMINDER_SENT"
        r2 = await engine.trigger_reminder(start.conversation_id)
        assert r2.state == "OPS_HANDOFF"
        assert "not return" in r2.messages[0]["text"].lower()
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_atomic_human_takeover_blocks_bot(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    await init_db(db_path)
    client = TMSClient(
        base_url="https://tms.local",
        api_key="tms_test_take",
        transport=_make_mock_transport(),
        db_path=db_path,
    )
    engine = NDREngine(db_path=db_path, nlu=FakeNLU([]), ledger=WriteLedgerCoordinator(db_path=db_path))
    try:
        start = await engine.start_conversation("DLVTAKE1", "tms_test_take", tms_client=client)
        # Simulate atomic ops takeover
        conn = await connect_db(db_path)
        try:
            await conn.execute(
                "UPDATE conversations SET owner = 'human', epoch = epoch + 1, state = 'HUMAN_OWNED' WHERE id = ?",
                (start.conversation_id,),
            )
            await conn.commit()
        finally:
            await conn.close()

        res = await engine.handle_customer_message(start.conversation_id, "STOP", tms_client=client)
        assert res.owner == "human"
        assert res.messages == []
    finally:
        await client.aclose()
