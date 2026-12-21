from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest

from app.core.db import connect_db, hash_api_key, init_db
from app.core.schemas import TMSWriteIntent
from app.tms.client import TMSClient
from app.tms.ledger import WriteLedgerCoordinator, compute_idempotency_key
from app.tms.poller import ingest_webhook_event, poll_once, upsert_ndr_event
from app.tms.rate_limiter import Priority, SlidingWindowRateLimiter

API_KEY = "test-tenant-key-123"
TENANT_HASH = hash_api_key(API_KEY)
BASE_URL = "https://mock-tms.local"


def _seed_ndr_event(awb: str = "DLVTEST0001") -> dict:
    return {
        "ndr_id": "NDRTEST0001",
        "awb": awb,
        "brand": "Wakefit",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "courier_remark": "Phone switched off",
        "attempt_no": 2,
        "attempted_at": "2026-12-20T09:00:00Z",
        "payment_mode": "COD",
        "cod_amount": 499,
        "customer": {"name": "Kavya Sharma", "phone": "9167021521", "preferred_language": "en"},
        "address": {"line1": "108, Civil Lines", "city": "Mumbai", "pincode": "400013"},
    }


@pytest.fixture
def temp_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "test_ndr.db"
    asyncio.run(init_db(db_path))
    return db_path


def test_lost_response_read_before_retry_single_mutation(temp_db: Path) -> None:
    """(a) Write succeeds server-side but ReadTimeout drops the response.

    Ledger must mark UNKNOWN, perform GET read-before-retry, detect the
    mutation already landed, and mark CONFIRMED with exactly 1 POST mutation.
    """
    server_state = {
        "mutations": 0,
        "seen_keys": [],
        "shipment": {
            "awb": "DLVTEST0001",
            "status": "NDR",
            "payment_mode": "COD",
            "address": {"line1": "108, Civil Lines", "city": "Mumbai", "pincode": "400013"},
            "next_attempt": None,
            "opted_out": False,
            "timeline": [],
        },
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/shipments/DLVTEST0001/reattempt":
            body = json.loads(request.content.decode("utf-8"))
            server_state["mutations"] += 1
            server_state["seen_keys"].append(request.headers.get("Idempotency-Key"))
            # Apply mutation server-side BEFORE dropping the response!
            server_state["shipment"]["status"] = "REATTEMPT_SCHEDULED"
            server_state["shipment"]["next_attempt"] = {
                "date": body["date"],
                "slot": body["slot"],
            }
            server_state["shipment"]["timeline"].append(
                {
                    "at": "2026-12-21T10:00:00Z",
                    "event": "REATTEMPT_SCHEDULED",
                    "detail": f"{body['date']} {body['slot']}: {body.get('note', '')}",
                }
            )
            raise httpx.ReadTimeout("simulated lost response", request=request)

        if request.method == "GET" and request.url.path == "/v1/shipments/DLVTEST0001":
            return httpx.Response(200, json=server_state["shipment"])

        return httpx.Response(404, json={"error": "not found"})

    async def run() -> None:
        await upsert_ndr_event(TENANT_HASH, _seed_ndr_event("DLVTEST0001"), db_path=temp_db)
        limiter = SlidingWindowRateLimiter(rpm=100)
        transport = httpx.MockTransport(handler)
        coordinator = WriteLedgerCoordinator(db_path=temp_db)
        intent = TMSWriteIntent(
            tenant_key_hash=TENANT_HASH,
            awb="DLVTEST0001",
            attempt_no=2,
            seq=1,
            action="reattempt",
            payload={"date": "2026-12-22", "slot": "evening", "note": "customer requested"},
        )
        expected_key = compute_idempotency_key(
            intent.awb, intent.attempt_no, intent.seq, intent.action, intent.payload
        )

        async with TMSClient(
            base_url=BASE_URL,
            api_key=API_KEY,
            rate_limiter=limiter,
            transport=transport,
            db_path=temp_db,
        ) as client:
            result = await coordinator.execute(client, intent, deadline_sec=5.0)
            assert result["status"] == "CONFIRMED"
            assert result["reconciled"] is True
            assert result["idempotency_key"] == expected_key
            assert server_state["mutations"] == 1
            assert server_state["seen_keys"] == [expected_key]

            # Repeat call must return cached CONFIRMED with zero additional TMS calls.
            cached_result = await coordinator.execute(client, intent, deadline_sec=5.0)
            assert cached_result["status"] == "CONFIRMED"
            assert cached_result["cached"] is True
            assert server_state["mutations"] == 1

        conn = await connect_db(temp_db)
        try:
            cur = await conn.execute(
                "SELECT status FROM write_ledger WHERE idempotency_key = ?", (expected_key,)
            )
            assert (await cur.fetchone())["status"] == "CONFIRMED"

            cur = await conn.execute(
                "SELECT event_type FROM shipment_events WHERE awb = ? ORDER BY id",
                ("DLVTEST0001",),
            )
            event_types = [r["event_type"] for r in await cur.fetchall()]
            assert "write_pending" in event_types
            assert "write_unknown" in event_types
            assert "reconciled" in event_types

            cur = await conn.execute(
                "SELECT status FROM shipments WHERE tenant_key_hash = ? AND awb = ?",
                (TENANT_HASH, "DLVTEST0001"),
            )
            assert (await cur.fetchone())["status"] == "REATTEMPT_SCHEDULED"
        finally:
            await conn.close()

    asyncio.run(run())


def test_500_then_retry_same_idempotency_key(temp_db: Path) -> None:
    """(b) First write returns HTTP 500 -> UNKNOWN -> GET absent -> retry with exact same key."""
    calls: list[tuple[str, str | None]] = []
    post_count = 0
    shipment_state = {
        "awb": "DLVTEST0002",
        "status": "NDR",
        "payment_mode": "COD",
        "address": {"line1": "108, Civil Lines", "city": "Mumbai", "pincode": "400013"},
        "next_attempt": None,
        "opted_out": False,
        "timeline": [],
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_count
        if request.method == "POST" and request.url.path == "/v1/shipments/DLVTEST0002/reattempt":
            post_count += 1
            idem_key = request.headers.get("Idempotency-Key")
            calls.append(("POST", idem_key))
            if post_count == 1:
                return httpx.Response(500, json={"error": "transient boom"})
            body = json.loads(request.content.decode("utf-8"))
            shipment_state["status"] = "REATTEMPT_SCHEDULED"
            shipment_state["next_attempt"] = {"date": body["date"], "slot": body["slot"]}
            return httpx.Response(200, json=shipment_state)

        if request.method == "GET" and request.url.path == "/v1/shipments/DLVTEST0002":
            calls.append(("GET", None))
            return httpx.Response(200, json=shipment_state)

        return httpx.Response(404)

    async def run() -> None:
        await upsert_ndr_event(TENANT_HASH, _seed_ndr_event("DLVTEST0002"), db_path=temp_db)
        limiter = SlidingWindowRateLimiter(rpm=100)
        coordinator = WriteLedgerCoordinator(db_path=temp_db)
        intent = TMSWriteIntent(
            tenant_key_hash=TENANT_HASH,
            awb="DLVTEST0002",
            attempt_no=2,
            seq=1,
            action="reattempt",
            payload={"date": "2026-12-23", "slot": "morning", "note": "retry test"},
        )
        expected_key = compute_idempotency_key(
            intent.awb, intent.attempt_no, intent.seq, intent.action, intent.payload
        )

        async with TMSClient(
            base_url=BASE_URL,
            api_key=API_KEY,
            rate_limiter=limiter,
            transport=httpx.MockTransport(handler),
            db_path=temp_db,
        ) as client:
            result = await coordinator.execute(client, intent, deadline_sec=5.0)
            assert result["status"] == "CONFIRMED"
            assert result["reconciled"] is False
            assert result["attempts"] == 2

        # Exact sequence: POST (500) -> GET (absent) -> POST (200)
        assert [c[0] for c in calls] == ["POST", "GET", "POST"]
        assert calls[0][1] == expected_key
        assert calls[2][1] == expected_key

    asyncio.run(run())


def test_429_honors_retry_after(temp_db: Path) -> None:
    """(c) 429 with Retry-After header records cooldown in limiter and retries after waiting."""
    attempts = 0
    timestamps: list[float] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        timestamps.append(time.monotonic())
        if attempts == 1:
            return httpx.Response(
                429,
                headers={"Retry-After": "0.25"},
                json={"error": "rate limited"},
            )
        return httpx.Response(200, json={"awb": "DLVTEST0003", "status": "NDR"})

    async def run() -> None:
        limiter = SlidingWindowRateLimiter(rpm=100)
        async with TMSClient(
            base_url=BASE_URL,
            api_key=API_KEY,
            rate_limiter=limiter,
            transport=httpx.MockTransport(handler),
            db_path=temp_db,
        ) as client:
            data = await client.get_shipment("DLVTEST0003", priority=Priority.HIGH)
            assert data["awb"] == "DLVTEST0003"
            assert attempts == 2
            elapsed = timestamps[1] - timestamps[0]
            assert elapsed >= 0.22

    asyncio.run(run())


def test_pagination_next_page_and_poller(temp_db: Path) -> None:
    """(d) iter_all_ndrs and poll_once follow next_page until null and persist poller_state."""
    pages = {
        1: {
            "data": [_seed_ndr_event("DLVPAGE1A"), _seed_ndr_event("DLVPAGE1B")],
            "page": 1,
            "per_page": 2,
            "total": 4,
            "next_page": 2,
        },
        2: {
            "data": [_seed_ndr_event("DLVPAGE2A"), _seed_ndr_event("DLVPAGE2B")],
            "page": 2,
            "per_page": 2,
            "total": 4,
            "next_page": None,
        },
    }
    requested_pages: list[int] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/ndr":
            p = int(request.url.params["page"])
            requested_pages.append(p)
            return httpx.Response(200, json=pages[p])
        return httpx.Response(404)

    async def run() -> None:
        limiter = SlidingWindowRateLimiter(rpm=100)
        async with TMSClient(
            base_url=BASE_URL,
            api_key=API_KEY,
            rate_limiter=limiter,
            transport=httpx.MockTransport(handler),
            db_path=temp_db,
        ) as client:
            items = [item async for item in client.iter_all_ndrs(per_page=2)]
            assert [i["awb"] for i in items] == [
                "DLVPAGE1A",
                "DLVPAGE1B",
                "DLVPAGE2A",
                "DLVPAGE2B",
            ]
            assert requested_pages == [1, 2]

            ingested = await poll_once(client, max_pages=5, per_page=2, db_path=temp_db)
            assert ingested == 4

        # Webhook ingestion test
        wh_awb = await ingest_webhook_event(
            TENANT_HASH,
            {"event": "ndr.created", "data": _seed_ndr_event("DLVWEBHOOK1")},
            db_path=temp_db,
        )
        assert wh_awb == "DLVWEBHOOK1"

        conn = await connect_db(temp_db)
        try:
            cur = await conn.execute(
                "SELECT last_page, total_ingested, last_polled_at FROM poller_state WHERE tenant_key_hash = ?",
                (TENANT_HASH,),
            )
            row = await cur.fetchone()
            assert row is not None
            assert row["last_page"] == 1  # wrapped back after reaching next_page=null
            assert row["total_ingested"] == 4
            assert row["last_polled_at"] is not None

            cur = await conn.execute("SELECT COUNT(*) AS cnt FROM shipments")
            assert (await cur.fetchone())["cnt"] == 5
        finally:
            await conn.close()

    asyncio.run(run())


def test_pincode_local_rejection_and_sqlite_cache(temp_db: Path) -> None:
    """(e) Invalid 5-digit PIN rejected locally with 0 TMS calls; valid 6-digit PIN cached in SQLite."""
    tms_hits: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        tms_hits.append(request.url.path)
        if request.url.path == "/v1/pincodes/560038":
            return httpx.Response(
                200, json={"pincode": "560038", "valid": True, "serviceable": True}
            )
        if request.url.path == "/v1/pincodes/999999":
            return httpx.Response(
                200, json={"pincode": "999999", "valid": True, "serviceable": False}
            )
        return httpx.Response(404)

    async def run() -> None:
        limiter = SlidingWindowRateLimiter(rpm=100)
        async with TMSClient(
            base_url=BASE_URL,
            api_key=API_KEY,
            rate_limiter=limiter,
            transport=httpx.MockTransport(handler),
            db_path=temp_db,
        ) as client:
            # Invalid 5-digit PIN -> rejected locally, 0 TMS hits.
            bad = await client.check_pincode("12345")
            assert bad == {
                "pincode": "12345",
                "valid": False,
                "serviceable": False,
                "source": "local",
            }
            assert tms_hits == []

            # Valid serviceable PIN -> hits TMS once, then served from SQLite cache.
            p1 = await client.check_pincode("560038")
            assert p1["valid"] is True and p1["serviceable"] is True
            assert p1["source"] == "tms"
            assert tms_hits == ["/v1/pincodes/560038"]

            p1_cached = await client.check_pincode("560038")
            assert p1_cached["valid"] is True and p1_cached["serviceable"] is True
            assert p1_cached["source"] == "cache"
            assert tms_hits == ["/v1/pincodes/560038"]

            # Valid unserviceable PIN -> also cached.
            p2 = await client.check_pincode("999999")
            assert p2["valid"] is True and p2["serviceable"] is False
            assert p2["source"] == "tms"
            p2_cached = await client.check_pincode("999999")
            assert p2_cached["source"] == "cache"
            assert tms_hits == ["/v1/pincodes/560038", "/v1/pincodes/999999"]

    asyncio.run(run())
