from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from app.core.config import get_settings
from app.core.db import connect_db
from app.core.schemas import TMSWriteIntent
from app.tms.client import TMSAmbiguousWriteError, TMSClient, TMSClientError
from app.tms.rate_limiter import Priority


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def compute_idempotency_key(
    awb: str,
    attempt_no: int,
    seq: int,
    action: str,
    payload: dict[str, Any],
) -> str:
    """Compute the locked deterministic SHA-256 idempotency key."""
    canonical = _canonical_json(payload)
    raw = f"{awb}|{attempt_no}|{seq}|{action}|{canonical}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _mutation_landed(
    action: str,
    payload: dict[str, Any],
    shipment: dict[str, Any],
) -> bool:
    """Inspect a read-back `GET /v1/shipments/{awb}` payload to check if the
    intended write already took effect server-side."""
    status = str(shipment.get("status") or "").upper()
    timeline = shipment.get("timeline") or []
    next_attempt = shipment.get("next_attempt") or {}
    address = shipment.get("address") or {}

    if action == "reattempt":
        req_date = str(payload.get("date") or "")
        req_slot = str(payload.get("slot") or "").lower()
        if (
            str(next_attempt.get("date") or "") == req_date
            and str(next_attempt.get("slot") or "").lower() == req_slot
        ):
            return True
        for ev in timeline:
            ev_name = str(ev.get("event") or "").upper()
            detail = str(ev.get("detail") or "").lower()
            if "REATTEMPT" in ev_name and req_date in detail and (not req_slot or req_slot in detail):
                return True
        return False

    if action == "address_update":
        req_line1 = str(payload.get("line1") or "").strip().lower()
        req_pin = str(payload.get("pincode") or "").strip()
        cur_line1 = str(address.get("line1") or "").strip().lower()
        cur_pin = str(address.get("pincode") or "").strip()
        if req_pin and cur_pin == req_pin and req_line1 and cur_line1 == req_line1:
            return True
        for ev in timeline:
            ev_name = str(ev.get("event") or "").upper()
            detail = str(ev.get("detail") or "").lower()
            if "ADDRESS" in ev_name and (req_pin and req_pin in detail):
                return True
        return False

    if action == "prepaid":
        if str(shipment.get("payment_mode") or "").upper() == "PREPAID":
            return True
        if shipment.get("payment_link"):
            return True
        for ev in timeline:
            ev_name = str(ev.get("event") or "").upper()
            detail = str(ev.get("detail") or "").upper()
            if "PREPAID" in ev_name or "PAYMENT_MODE" in ev_name or "PREPAID" in detail:
                return True
        return False

    if action == "rto":
        if "RTO" in status:
            return True
        for ev in timeline:
            ev_name = str(ev.get("event") or "").upper()
            if "RTO" in ev_name:
                return True
        return False

    if action == "opt_out":
        if bool(shipment.get("opted_out")):
            return True
        for ev in timeline:
            ev_name = str(ev.get("event") or "").upper()
            if "OPT_OUT" in ev_name or "OPTED_OUT" in ev_name:
                return True
        return False

    return False


async def _dispatch_write(
    client: TMSClient,
    intent: TMSWriteIntent,
    idempotency_key: str,
) -> dict[str, Any]:
    action = intent.action
    p = intent.payload
    awb = intent.awb

    if action == "reattempt":
        return await client.schedule_reattempt(
            awb=awb,
            date=str(p["date"]),
            slot=str(p["slot"]),
            note=str(p.get("note", "")),
            idempotency_key=idempotency_key,
            priority=Priority.HIGH,
        )
    if action == "address_update":
        return await client.update_address(
            awb=awb,
            line1=str(p["line1"]),
            landmark=str(p.get("landmark", "")),
            city=str(p["city"]),
            pincode=str(p["pincode"]),
            idempotency_key=idempotency_key,
            priority=Priority.HIGH,
        )
    if action == "prepaid":
        return await client.switch_to_prepaid(
            awb=awb,
            idempotency_key=idempotency_key,
            priority=Priority.HIGH,
        )
    if action == "rto":
        return await client.mark_rto(
            awb=awb,
            reason=str(p.get("reason", "customer_requested")),
            idempotency_key=idempotency_key,
            priority=Priority.HIGH,
        )
    if action == "opt_out":
        return await client.opt_out(
            awb=awb,
            idempotency_key=idempotency_key,
            priority=Priority.HIGH,
        )
    raise ValueError(f"Unsupported TMS write action: {action}")


def _default_shipment_status(action: str) -> str:
    return {
        "reattempt": "REATTEMPT_SCHEDULED",
        "address_update": "ADDRESS_UPDATED",
        "prepaid": "PREPAID_SWITCHED",
        "rto": "RTO_INITIATED",
        "opt_out": "OPTED_OUT",
    }.get(action, "NDR_OPEN")


class WriteLedgerCoordinator:
    """Durable write-ahead ledger with per-AWB locking and read-before-retry."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else None
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}

    def _get_lock(self, tenant_key_hash: str, awb: str) -> asyncio.Lock:
        key = (tenant_key_hash, awb)
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    async def _log_event(
        self,
        conn: Any,
        tenant_key_hash: str,
        awb: str,
        event_type: str,
        detail: dict[str, Any],
    ) -> None:
        await conn.execute(
            """
            INSERT INTO shipment_events (tenant_key_hash, awb, event_type, detail_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (tenant_key_hash, awb, event_type, json.dumps(detail), _utc_now_iso()),
        )

    async def _apply_shipment_update(
        self,
        conn: Any,
        tenant_key_hash: str,
        awb: str,
        action: str,
        payload: dict[str, Any],
        response_data: dict[str, Any],
    ) -> None:
        new_status = response_data.get("status") or _default_shipment_status(action)
        payment_link = response_data.get("payment_link")
        payment_mode = response_data.get("payment_mode")
        opted_out_flag = 1 if (response_data.get("opted_out") or action == "opt_out") else None
        addr = response_data.get("address") if isinstance(response_data.get("address"), dict) else {}
        new_pincode = payload.get("pincode") if action == "address_update" else addr.get("pincode")
        new_city = payload.get("city") if action == "address_update" else addr.get("city")

        updates = ["status = ?", "updated_at = ?"]
        params: list[Any] = [new_status, _utc_now_iso()]

        if payment_link is not None:
            updates.append("payment_link = ?")
            params.append(payment_link)
        if payment_mode is not None:
            updates.append("payment_mode = ?")
            params.append(payment_mode)
        if opted_out_flag is not None:
            updates.append("opted_out = ?")
            params.append(opted_out_flag)
        if new_pincode:
            updates.append("pincode = ?")
            params.append(str(new_pincode))
        if new_city:
            updates.append("city = ?")
            params.append(str(new_city))

        params.extend([tenant_key_hash, awb])
        await conn.execute(
            f"UPDATE shipments SET {', '.join(updates)} WHERE tenant_key_hash = ? AND awb = ?",
            params,
        )

    async def _mark_confirmed(
        self,
        tenant_key_hash: str,
        awb: str,
        idempotency_key: str,
        action: str,
        payload: dict[str, Any],
        response_data: dict[str, Any],
        http_status: Optional[int],
        event_type: str = "write_confirmed",
    ) -> None:
        now = _utc_now_iso()
        conn = await connect_db(self.db_path)
        try:
            await conn.execute(
                """
                UPDATE write_ledger
                SET status = 'CONFIRMED',
                    http_status = ?,
                    response_json = ?,
                    last_error = NULL,
                    updated_at = ?
                WHERE idempotency_key = ?
                """,
                (http_status, json.dumps(response_data), now, idempotency_key),
            )
            await self._apply_shipment_update(
                conn, tenant_key_hash, awb, action, payload, response_data
            )
            await self._log_event(
                conn,
                tenant_key_hash,
                awb,
                event_type,
                {
                    "idempotency_key": idempotency_key,
                    "action": action,
                    "http_status": http_status,
                },
            )
            await conn.commit()
        finally:
            await conn.close()

    async def _mark_unknown(
        self,
        tenant_key_hash: str,
        awb: str,
        idempotency_key: str,
        action: str,
        error_msg: str,
        http_status: Optional[int] = None,
    ) -> None:
        now = _utc_now_iso()
        conn = await connect_db(self.db_path)
        try:
            await conn.execute(
                """
                UPDATE write_ledger
                SET status = 'UNKNOWN',
                    http_status = ?,
                    last_error = ?,
                    updated_at = ?
                WHERE idempotency_key = ?
                """,
                (http_status, error_msg, now, idempotency_key),
            )
            await self._log_event(
                conn,
                tenant_key_hash,
                awb,
                "write_unknown",
                {
                    "idempotency_key": idempotency_key,
                    "action": action,
                    "error": error_msg,
                    "http_status": http_status,
                },
            )
            await conn.commit()
        finally:
            await conn.close()

    async def _mark_failed(
        self,
        tenant_key_hash: str,
        awb: str,
        idempotency_key: str,
        action: str,
        error_msg: str,
        http_status: Optional[int] = None,
    ) -> None:
        now = _utc_now_iso()
        conn = await connect_db(self.db_path)
        try:
            await conn.execute(
                """
                UPDATE write_ledger
                SET status = 'FAILED',
                    http_status = ?,
                    last_error = ?,
                    updated_at = ?
                WHERE idempotency_key = ?
                """,
                (http_status, error_msg, now, idempotency_key),
            )
            await self._log_event(
                conn,
                tenant_key_hash,
                awb,
                "write_failed",
                {
                    "idempotency_key": idempotency_key,
                    "action": action,
                    "error": error_msg,
                    "http_status": http_status,
                },
            )
            await conn.commit()
        finally:
            await conn.close()

    async def _increment_attempts(self, idempotency_key: str) -> int:
        now = _utc_now_iso()
        conn = await connect_db(self.db_path)
        try:
            await conn.execute(
                """
                UPDATE write_ledger
                SET attempts = attempts + 1, updated_at = ?
                WHERE idempotency_key = ?
                """,
                (now, idempotency_key),
            )
            cur = await conn.execute(
                "SELECT attempts FROM write_ledger WHERE idempotency_key = ?",
                (idempotency_key,),
            )
            row = await cur.fetchone()
            await conn.commit()
            return int(row["attempts"]) if row else 0
        finally:
            await conn.close()

    async def _load_row(self, idempotency_key: str) -> Optional[dict[str, Any]]:
        conn = await connect_db(self.db_path)
        try:
            cur = await conn.execute(
                "SELECT * FROM write_ledger WHERE idempotency_key = ?",
                (idempotency_key,),
            )
            row = await cur.fetchone()
            return dict(row) if row else None
        finally:
            await conn.close()

    async def execute(
        self,
        client: TMSClient,
        intent: TMSWriteIntent,
        deadline_sec: float = 25.0,
    ) -> dict[str, Any]:
        """Execute a TMS write with WAL persistence, idempotency, and read-before-retry."""
        idempotency_key = compute_idempotency_key(
            awb=intent.awb,
            attempt_no=intent.attempt_no,
            seq=intent.seq,
            action=intent.action,
            payload=intent.payload,
        )
        canonical_payload = _canonical_json(intent.payload)
        lock = self._get_lock(intent.tenant_key_hash, intent.awb)

        async with lock:
            existing = await self._load_row(idempotency_key)
            if existing and existing["status"] == "CONFIRMED":
                cached_resp = json.loads(existing["response_json"]) if existing["response_json"] else {}
                return {
                    "idempotency_key": idempotency_key,
                    "status": "CONFIRMED",
                    "action": intent.action,
                    "awb": intent.awb,
                    "response": cached_resp,
                    "cached": True,
                    "reconciled": False,
                    "attempts": int(existing["attempts"]),
                    "http_status": existing["http_status"],
                    "last_error": None,
                }

            need_read_first = existing is not None and existing["status"] in ("PENDING", "UNKNOWN")

            if existing is None:
                now = _utc_now_iso()
                conn = await connect_db(self.db_path)
                try:
                    await conn.execute(
                        """
                        INSERT INTO write_ledger (
                            idempotency_key, tenant_key_hash, awb, attempt_no, seq,
                            action, canonical_payload, status, attempts, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', 0, ?, ?)
                        """,
                        (
                            idempotency_key,
                            intent.tenant_key_hash,
                            intent.awb,
                            intent.attempt_no,
                            intent.seq,
                            intent.action,
                            canonical_payload,
                            now,
                            now,
                        ),
                    )
                    await self._log_event(
                        conn,
                        intent.tenant_key_hash,
                        intent.awb,
                        "write_pending",
                        {
                            "idempotency_key": idempotency_key,
                            "action": intent.action,
                            "attempt_no": intent.attempt_no,
                            "seq": intent.seq,
                        },
                    )
                    await conn.commit()
                finally:
                    await conn.close()

            deadline = time.monotonic() + max(0.5, deadline_sec)
            last_error: Optional[str] = None
            last_http_status: Optional[int] = None
            attempts = int(existing["attempts"]) if existing else 0
            retry_idx = 0

            while True:
                if need_read_first:
                    try:
                        shipment = await client.get_shipment(intent.awb, priority=Priority.HIGH)
                        if _mutation_landed(intent.action, intent.payload, shipment):
                            await self._mark_confirmed(
                                tenant_key_hash=intent.tenant_key_hash,
                                awb=intent.awb,
                                idempotency_key=idempotency_key,
                                action=intent.action,
                                payload=intent.payload,
                                response_data=shipment,
                                http_status=200,
                                event_type="reconciled",
                            )
                            return {
                                "idempotency_key": idempotency_key,
                                "status": "CONFIRMED",
                                "action": intent.action,
                                "awb": intent.awb,
                                "response": shipment,
                                "cached": False,
                                "reconciled": True,
                                "attempts": attempts,
                                "http_status": 200,
                                "last_error": None,
                            }
                    except TMSClientError as read_exc:
                        last_error = f"read_before_retry_failed: {read_exc}"
                        if time.monotonic() >= deadline:
                            return {
                                "idempotency_key": idempotency_key,
                                "status": "UNKNOWN",
                                "action": intent.action,
                                "awb": intent.awb,
                                "response": None,
                                "cached": False,
                                "reconciled": False,
                                "attempts": attempts,
                                "http_status": last_http_status,
                                "last_error": last_error,
                            }
                        await asyncio.sleep(min(0.25, max(0.05, deadline - time.monotonic())))
                        continue

                if time.monotonic() >= deadline and attempts > 0:
                    return {
                        "idempotency_key": idempotency_key,
                        "status": "UNKNOWN",
                        "action": intent.action,
                        "awb": intent.awb,
                        "response": None,
                        "cached": False,
                        "reconciled": False,
                        "attempts": attempts,
                        "http_status": last_http_status,
                        "last_error": last_error or "deadline_exceeded",
                    }

                attempts = await self._increment_attempts(idempotency_key)
                try:
                    res = await _dispatch_write(client, intent, idempotency_key)
                    resp_data = res.get("data") or {}
                    http_status = res.get("http_status", 200)
                    await self._mark_confirmed(
                        tenant_key_hash=intent.tenant_key_hash,
                        awb=intent.awb,
                        idempotency_key=idempotency_key,
                        action=intent.action,
                        payload=intent.payload,
                        response_data=resp_data,
                        http_status=http_status,
                        event_type="write_confirmed",
                    )
                    return {
                        "idempotency_key": idempotency_key,
                        "status": "CONFIRMED",
                        "action": intent.action,
                        "awb": intent.awb,
                        "response": resp_data,
                        "cached": False,
                        "reconciled": False,
                        "attempts": attempts,
                        "http_status": http_status,
                        "last_error": None,
                    }
                except TMSAmbiguousWriteError as exc:
                    last_error = str(exc)
                    last_http_status = exc.status_code
                    await self._mark_unknown(
                        tenant_key_hash=intent.tenant_key_hash,
                        awb=intent.awb,
                        idempotency_key=idempotency_key,
                        action=intent.action,
                        error_msg=last_error,
                        http_status=last_http_status,
                    )
                    # Always read-before-retry after an ambiguous write.
                    need_read_first = True
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return {
                            "idempotency_key": idempotency_key,
                            "status": "UNKNOWN",
                            "action": intent.action,
                            "awb": intent.awb,
                            "response": None,
                            "cached": False,
                            "reconciled": False,
                            "attempts": attempts,
                            "http_status": last_http_status,
                            "last_error": last_error,
                        }
                    backoff = min(0.1 * (2 ** retry_idx), 1.0, max(0.01, remaining * 0.25))
                    retry_idx += 1
                    await asyncio.sleep(backoff)
                except TMSClientError as exc:
                    last_error = str(exc)
                    last_http_status = exc.status_code
                    await self._mark_failed(
                        tenant_key_hash=intent.tenant_key_hash,
                        awb=intent.awb,
                        idempotency_key=idempotency_key,
                        action=intent.action,
                        error_msg=last_error,
                        http_status=last_http_status,
                    )
                    return {
                        "idempotency_key": idempotency_key,
                        "status": "FAILED",
                        "action": intent.action,
                        "awb": intent.awb,
                        "response": None,
                        "cached": False,
                        "reconciled": False,
                        "attempts": attempts,
                        "http_status": last_http_status,
                        "last_error": last_error,
                    }

    async def reconcile_one(
        self,
        client: TMSClient,
        idempotency_key: str,
        deadline_sec: float = 15.0,
    ) -> dict[str, Any]:
        """Manually reconcile a single ledger row (e.g., from the Ops Console)."""
        row = await self._load_row(idempotency_key)
        if row is None:
            raise KeyError(f"write_ledger row not found: {idempotency_key}")

        payload = json.loads(row["canonical_payload"])
        if row["status"] == "CONFIRMED":
            resp = json.loads(row["response_json"]) if row["response_json"] else {}
            return {
                "idempotency_key": idempotency_key,
                "status": "CONFIRMED",
                "action": row["action"],
                "awb": row["awb"],
                "response": resp,
                "cached": True,
                "reconciled": False,
                "attempts": int(row["attempts"]),
                "http_status": row["http_status"],
                "last_error": None,
            }

        intent = TMSWriteIntent(
            tenant_key_hash=row["tenant_key_hash"],
            awb=row["awb"],
            attempt_no=int(row["attempt_no"]),
            seq=int(row["seq"]),
            action=row["action"],
            payload=payload,
        )
        return await self.execute(client, intent, deadline_sec=deadline_sec)

    async def reconcile_on_startup(
        self,
        api_key_resolver: Optional[Callable[[str], Optional[str]]] = None,
        transport: Optional[Any] = None,
    ) -> int:
        """Reconcile any PENDING/UNKNOWN writes left over from a previous run."""
        if api_key_resolver is None:
            return 0

        conn = await connect_db(self.db_path)
        try:
            cur = await conn.execute(
                """
                SELECT idempotency_key, tenant_key_hash
                FROM write_ledger
                WHERE status IN ('PENDING', 'UNKNOWN')
                ORDER BY created_at ASC
                """
            )
            rows = await cur.fetchall()
        finally:
            await conn.close()

        reconciled_count = 0
        settings = get_settings()
        clients: dict[str, TMSClient] = {}
        try:
            for row in rows:
                t_hash = row["tenant_key_hash"]
                api_key = api_key_resolver(t_hash)
                if not api_key:
                    continue
                client = clients.get(t_hash)
                if client is None:
                    client = TMSClient(
                        base_url=settings.TMS_BASE_URL,
                        api_key=api_key,
                        transport=transport,
                        db_path=self.db_path,
                    )
                    clients[t_hash] = client
                result = await self.reconcile_one(client, row["idempotency_key"])
                if result.get("status") == "CONFIRMED":
                    reconciled_count += 1
        finally:
            for client in clients.values():
                await client.aclose()

        return reconciled_count
