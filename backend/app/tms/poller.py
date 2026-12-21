from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.core.db import connect_db
from app.tms.client import TMSClient
from app.tms.rate_limiter import Priority


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def upsert_ndr_event(
    tenant_key_hash: str,
    ndr_event: dict[str, Any],
    db_path: Optional[Path] = None,
) -> str:
    """Insert or update a shipment row from a TMS NDR event and log `ndr_ingested`."""
    awb = str(ndr_event["awb"])
    ndr_id = ndr_event.get("ndr_id")
    brand = ndr_event.get("brand")
    attempt_no = int(ndr_event.get("attempt_no") or 1)
    reason_code = str(ndr_event.get("reason_code") or "UNKNOWN")
    courier_remark = ndr_event.get("courier_remark")
    payment_mode = ndr_event.get("payment_mode") or "COD"
    cod_amount = float(ndr_event.get("cod_amount") or 0.0)
    customer = ndr_event.get("customer") if isinstance(ndr_event.get("customer"), dict) else {}
    preferred_language = customer.get("preferred_language") or ndr_event.get("preferred_language")
    address = ndr_event.get("address") if isinstance(ndr_event.get("address"), dict) else {}
    pincode = address.get("pincode")
    city = address.get("city")
    now = _utc_now_iso()
    raw_json = json.dumps(ndr_event)

    conn = await connect_db(db_path)
    try:
        await conn.execute(
            """
            INSERT INTO shipments (
                tenant_key_hash, awb, ndr_id, brand, attempt_no,
                reason_code, courier_remark, status, payment_mode, cod_amount,
                preferred_language, pincode, city, raw_tms_json,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'NDR_OPEN', ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(tenant_key_hash, awb) DO UPDATE SET
                ndr_id = COALESCE(excluded.ndr_id, shipments.ndr_id),
                brand = COALESCE(excluded.brand, shipments.brand),
                attempt_no = excluded.attempt_no,
                reason_code = excluded.reason_code,
                courier_remark = COALESCE(excluded.courier_remark, shipments.courier_remark),
                payment_mode = COALESCE(excluded.payment_mode, shipments.payment_mode),
                cod_amount = excluded.cod_amount,
                preferred_language = COALESCE(excluded.preferred_language, shipments.preferred_language),
                pincode = COALESCE(excluded.pincode, shipments.pincode),
                city = COALESCE(excluded.city, shipments.city),
                raw_tms_json = excluded.raw_tms_json,
                updated_at = excluded.updated_at
            """,
            (
                tenant_key_hash,
                awb,
                ndr_id,
                brand,
                attempt_no,
                reason_code,
                courier_remark,
                payment_mode,
                cod_amount,
                preferred_language,
                pincode,
                city,
                raw_json,
                now,
                now,
            ),
        )
        await conn.execute(
            """
            INSERT INTO shipment_events (tenant_key_hash, awb, event_type, detail_json, created_at)
            VALUES (?, ?, 'ndr_ingested', ?, ?)
            """,
            (
                tenant_key_hash,
                awb,
                json.dumps(
                    {
                        "ndr_id": ndr_id,
                        "attempt_no": attempt_no,
                        "reason_code": reason_code,
                        "brand": brand,
                    }
                ),
                now,
            ),
        )
        await conn.commit()
    finally:
        await conn.close()
    return awb


async def poll_once(
    client: TMSClient,
    max_pages: int = 5,
    per_page: int = 50,
    db_path: Optional[Path] = None,
) -> int:
    """Poll open NDR pages from TMS, persisting progress in `poller_state`."""
    effective_db = db_path or client.db_path
    tenant_key_hash = client.tenant_key_hash

    conn = await connect_db(effective_db)
    try:
        cur = await conn.execute(
            "SELECT last_page, total_ingested FROM poller_state WHERE tenant_key_hash = ?",
            (tenant_key_hash,),
        )
        row = await cur.fetchone()
        start_page = int(row["last_page"]) if row else 1
        prev_total = int(row["total_ingested"]) if row else 0
    finally:
        await conn.close()

    ingested = 0
    current_page: Optional[int] = start_page
    pages_fetched = 0

    while current_page is not None and pages_fetched < max_pages:
        payload = await client.list_ndrs(
            status="open",
            page=current_page,
            per_page=per_page,
            priority=Priority.LOW,
        )
        pages_fetched += 1
        events = payload.get("data") or []
        for event in events:
            await upsert_ndr_event(tenant_key_hash, event, db_path=effective_db)
            ingested += 1

        next_page = payload.get("next_page")
        current_page = int(next_page) if next_page is not None else None

    # Wrap back to page 1 after reaching the end so subsequent polls catch new events.
    persisted_page = current_page if current_page is not None else 1
    now = _utc_now_iso()
    conn = await connect_db(effective_db)
    try:
        await conn.execute(
            """
            INSERT INTO poller_state (tenant_key_hash, last_page, last_polled_at, total_ingested)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(tenant_key_hash) DO UPDATE SET
                last_page = excluded.last_page,
                last_polled_at = excluded.last_polled_at,
                total_ingested = excluded.total_ingested
            """,
            (tenant_key_hash, persisted_page, now, prev_total + ingested),
        )
        await conn.commit()
    finally:
        await conn.close()

    return ingested


async def ingest_webhook_event(
    tenant_key_hash: str,
    payload: dict[str, Any],
    db_path: Optional[Path] = None,
) -> Optional[str]:
    """Ingest a `ndr.created` webhook callback payload into `shipments`."""
    ndr_event = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not ndr_event or "awb" not in ndr_event:
        return None
    return await upsert_ndr_event(tenant_key_hash, ndr_event, db_path=db_path)
