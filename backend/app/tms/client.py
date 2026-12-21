from __future__ import annotations

import asyncio
import json
import random
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Optional

import httpx

from app.core.db import connect_db, hash_api_key
from app.tms.rate_limiter import Priority, SlidingWindowRateLimiter, get_rate_limiter

_PINCODE_RE = re.compile(r"^[0-9]{6}$")


class TMSClientError(Exception):
    """Raised on non-retryable 4xx errors or exhausted read retries."""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        response_text: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response_text = response_text


class TMSAmbiguousWriteError(TMSClientError):
    """Raised when a write request times out, drops, or returns 5xx.

    The server may or may not have applied the mutation. Callers (the write
    ledger coordinator) MUST mark the write as UNKNOWN and perform
    read-before-retry reconciliation before resending.
    """


def _parse_retry_after(header_value: Optional[str], default: float = 1.0) -> float:
    if not header_value:
        return default
    try:
        return max(0.0, float(header_value.strip()))
    except (TypeError, ValueError):
        return default


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class TMSClient:
    """Async client for the Mock TMS Sandbox API."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        rate_limiter: Optional[SlidingWindowRateLimiter] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        db_path: Optional[Path] = None,
        timeout: float = 10.0,
        max_read_retries: int = 3,
        max_429_retries: int = 3,
        backoff_base: float = 0.25,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.tenant_key_hash = hash_api_key(api_key)
        self.rate_limiter = rate_limiter or get_rate_limiter()
        self.db_path = Path(db_path) if db_path else None
        self.max_read_retries = max_read_retries
        self.max_429_retries = max_429_retries
        self.backoff_base = backoff_base
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Accept": "application/json",
            },
            timeout=timeout,
            transport=transport,
        )

    async def __aenter__(self) -> "TMSClient":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    def _jittered_backoff(self, attempt: int) -> float:
        base = self.backoff_base * (2 ** attempt)
        return base + random.uniform(0.0, base * 0.5)

    async def _request_read(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict[str, Any]] = None,
        priority: Priority = Priority.HIGH,
    ) -> dict[str, Any]:
        last_error: Optional[Exception] = None
        for attempt in range(self.max_read_retries + 1):
            await self.rate_limiter.acquire(self.tenant_key_hash, priority=priority)
            try:
                resp = await self._client.request(method, path, params=params)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                if attempt >= self.max_read_retries:
                    raise TMSClientError(f"TMS read failed after retries: {exc}") from exc
                await asyncio.sleep(self._jittered_backoff(attempt))
                continue

            if resp.status_code == 429:
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                self.rate_limiter.record_retry_after(self.tenant_key_hash, retry_after)
                if attempt >= self.max_read_retries:
                    raise TMSClientError(
                        f"TMS read rate-limited (429) on {path}",
                        status_code=429,
                        response_text=resp.text,
                    )
                await asyncio.sleep(retry_after + random.uniform(0.0, 0.1))
                continue

            if 500 <= resp.status_code < 600:
                if attempt >= self.max_read_retries:
                    raise TMSClientError(
                        f"TMS read failed with HTTP {resp.status_code} on {path}",
                        status_code=resp.status_code,
                        response_text=resp.text,
                    )
                await asyncio.sleep(self._jittered_backoff(attempt))
                continue

            if 400 <= resp.status_code < 500:
                raise TMSClientError(
                    f"TMS read rejected with HTTP {resp.status_code} on {path}: {resp.text}",
                    status_code=resp.status_code,
                    response_text=resp.text,
                )

            return resp.json()

        raise TMSClientError(f"TMS read failed: {last_error}")

    async def _request_write(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any],
        idempotency_key: str,
        priority: Priority = Priority.HIGH,
    ) -> dict[str, Any]:
        headers = {"Idempotency-Key": idempotency_key}
        for attempt in range(self.max_429_retries + 1):
            await self.rate_limiter.acquire(self.tenant_key_hash, priority=priority)
            try:
                resp = await self._client.request(
                    method,
                    path,
                    json=json_body,
                    headers=headers,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                raise TMSAmbiguousWriteError(
                    f"Ambiguous write on {path}: {type(exc).__name__}: {exc}"
                ) from exc

            if resp.status_code == 429:
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                self.rate_limiter.record_retry_after(self.tenant_key_hash, retry_after)
                if attempt >= self.max_429_retries:
                    raise TMSClientError(
                        f"TMS write rate-limited (429) on {path}",
                        status_code=429,
                        response_text=resp.text,
                    )
                await asyncio.sleep(retry_after + random.uniform(0.0, 0.1))
                continue

            if 500 <= resp.status_code < 600:
                raise TMSAmbiguousWriteError(
                    f"Ambiguous write HTTP {resp.status_code} on {path}: {resp.text}",
                    status_code=resp.status_code,
                    response_text=resp.text,
                )

            if 400 <= resp.status_code < 500:
                raise TMSClientError(
                    f"TMS write rejected with HTTP {resp.status_code} on {path}: {resp.text}",
                    status_code=resp.status_code,
                    response_text=resp.text,
                )

            data = resp.json() if resp.content else {}
            return {
                "http_status": resp.status_code,
                "data": data,
            }

        raise TMSClientError(f"TMS write rate-limited on {path}", status_code=429)

    async def list_ndrs(
        self,
        status: str = "open",
        page: int = 1,
        per_page: int = 50,
        awb: Optional[str] = None,
        priority: Priority = Priority.LOW,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "status": status,
            "page": page,
            "per_page": per_page,
        }
        if awb:
            params["awb"] = awb
        return await self._request_read("GET", "/v1/ndr", params=params, priority=priority)

    async def iter_all_ndrs(
        self,
        status: str = "open",
        per_page: int = 50,
        max_pages: Optional[int] = None,
        start_page: int = 1,
        priority: Priority = Priority.LOW,
    ) -> AsyncIterator[dict[str, Any]]:
        page: Optional[int] = start_page
        pages_fetched = 0
        while page is not None:
            if max_pages is not None and pages_fetched >= max_pages:
                break
            payload = await self.list_ndrs(
                status=status,
                page=page,
                per_page=per_page,
                priority=priority,
            )
            pages_fetched += 1
            for item in payload.get("data", []):
                yield item
            next_page = payload.get("next_page")
            page = int(next_page) if next_page is not None else None

    async def get_shipment(
        self,
        awb: str,
        priority: Priority = Priority.HIGH,
    ) -> dict[str, Any]:
        return await self._request_read("GET", f"/v1/shipments/{awb}", priority=priority)

    async def _get_cached_pincode(self, pincode: str) -> Optional[dict[str, Any]]:
        conn = await connect_db(self.db_path)
        try:
            cur = await conn.execute(
                "SELECT pincode, valid, serviceable, response_json FROM pincode_cache WHERE pincode = ?",
                (pincode,),
            )
            row = await cur.fetchone()
            if row is None:
                return None
            try:
                data = json.loads(row["response_json"])
            except json.JSONDecodeError:
                data = {
                    "pincode": row["pincode"],
                    "valid": bool(row["valid"]),
                    "serviceable": bool(row["serviceable"]),
                }
            data["source"] = "cache"
            return data
        finally:
            await conn.close()

    async def _cache_pincode(self, pincode: str, data: dict[str, Any]) -> None:
        conn = await connect_db(self.db_path)
        try:
            await conn.execute(
                """
                INSERT INTO pincode_cache (pincode, valid, serviceable, response_json, fetched_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(pincode) DO UPDATE SET
                    valid = excluded.valid,
                    serviceable = excluded.serviceable,
                    response_json = excluded.response_json,
                    fetched_at = excluded.fetched_at
                """,
                (
                    pincode,
                    1 if data.get("valid") else 0,
                    1 if data.get("serviceable") else 0,
                    json.dumps(data),
                    _utc_now_iso(),
                ),
            )
            await conn.commit()
        finally:
            await conn.close()

    async def check_pincode(
        self,
        pincode: str,
        priority: Priority = Priority.HIGH,
    ) -> dict[str, Any]:
        raw = "" if pincode is None else str(pincode).strip()
        if not _PINCODE_RE.fullmatch(raw):
            return {
                "pincode": pincode,
                "valid": False,
                "serviceable": False,
                "source": "local",
            }

        cached = await self._get_cached_pincode(raw)
        if cached is not None:
            return cached

        resp = await self._request_read("GET", f"/v1/pincodes/{raw}", priority=priority)
        result = {
            "pincode": resp.get("pincode", raw),
            "valid": bool(resp.get("valid", False)),
            "serviceable": bool(resp.get("serviceable", False)),
        }
        await self._cache_pincode(raw, result)
        result["source"] = "tms"
        return result

    async def create_sandbox_ndr(
        self,
        reason_code: str,
        language: str = "en",
        customer_name: str = "Test Customer",
        priority: Priority = Priority.HIGH,
    ) -> dict[str, Any]:
        await self.rate_limiter.acquire(self.tenant_key_hash, priority=priority)
        resp = await self._client.post(
            "/v1/sandbox/ndr",
            json={
                "reason_code": reason_code,
                "language": language,
                "customer_name": customer_name,
            },
        )
        if resp.status_code == 429:
            retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
            self.rate_limiter.record_retry_after(self.tenant_key_hash, retry_after)
            raise TMSClientError("Sandbox NDR creation rate-limited", status_code=429)
        if resp.status_code >= 400:
            raise TMSClientError(
                f"Failed to create sandbox NDR: HTTP {resp.status_code} {resp.text}",
                status_code=resp.status_code,
                response_text=resp.text,
            )
        return resp.json()

    async def schedule_reattempt(
        self,
        awb: str,
        date: str,
        slot: str,
        note: str,
        idempotency_key: str,
        priority: Priority = Priority.HIGH,
    ) -> dict[str, Any]:
        return await self._request_write(
            "POST",
            f"/v1/shipments/{awb}/reattempt",
            json_body={"date": date, "slot": slot, "note": note},
            idempotency_key=idempotency_key,
            priority=priority,
        )

    async def update_address(
        self,
        awb: str,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        idempotency_key: str,
        priority: Priority = Priority.HIGH,
    ) -> dict[str, Any]:
        return await self._request_write(
            "POST",
            f"/v1/shipments/{awb}/address",
            json_body={
                "line1": line1,
                "landmark": landmark,
                "city": city,
                "pincode": pincode,
            },
            idempotency_key=idempotency_key,
            priority=priority,
        )

    async def switch_to_prepaid(
        self,
        awb: str,
        idempotency_key: str,
        priority: Priority = Priority.HIGH,
    ) -> dict[str, Any]:
        return await self._request_write(
            "POST",
            f"/v1/shipments/{awb}/payment-mode",
            json_body={"mode": "prepaid"},
            idempotency_key=idempotency_key,
            priority=priority,
        )

    async def mark_rto(
        self,
        awb: str,
        reason: str,
        idempotency_key: str,
        priority: Priority = Priority.HIGH,
    ) -> dict[str, Any]:
        return await self._request_write(
            "POST",
            f"/v1/shipments/{awb}/rto",
            json_body={"reason": reason},
            idempotency_key=idempotency_key,
            priority=priority,
        )

    async def opt_out(
        self,
        awb: str,
        idempotency_key: str,
        priority: Priority = Priority.HIGH,
    ) -> dict[str, Any]:
        return await self._request_write(
            "POST",
            f"/v1/shipments/{awb}/opt-out",
            json_body={},
            idempotency_key=idempotency_key,
            priority=priority,
        )
