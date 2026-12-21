# Mock TMS Sandbox — Verified API Contract

**Status:** **LIVE & VERIFIED** on `2026-12-21`
**Base URL:** `https://d2fx6o52qv8n2b.cloudfront.net`
**Auth:** `Authorization: Bearer <api_key>` (tenant key provisioned and saved to gitignored `.env`).

---

## 1. Rate Limit, Faults & Client Policy
- **Limit:** `30` requests per minute per API key (`429` + `Retry-After` header).
- **Flakiness:** Random `5xx` responses and simulated "lost response" writes (write succeeds server-side, response dropped/times out).
- **Our Client Policy:** Shared per-API-key sliding-window limiter at **27 RPM**, honoring `Retry-After`, prioritizing live `/api/eval/*` and chat writes ahead of background polling.

---

## 2. Verified Endpoints

### Provision Sandbox Tenant
- `POST /v1/sandbox/tenants`
- Request: `{"name": "dellivery-ndr-rescue-phase1"}`
- Response keys: `["tenant_id", "api_key", "ndr_events"]` (seeds its own copy of 2,000 NDR events with tenant-specific `NDR...` and `DLV...` prefixes).

### List NDR Events (Paginated)
- `GET /v1/ndr?status=open|closed&page=1&per_page=50` (also supports `?awb=<awb>`)
- Response (`200`):
  ```json
  {
    "data": [
      {
        "ndr_id": "NDR29BE00001",
        "awb": "DLV29BE100000",
        "brand": "Wakefit",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "courier_remark": "Phone switched off, no answer at door",
        "attempt_no": 2,
        "attempted_at": "2026-12-18T02:16:14.662Z",
        "payment_mode": "COD",
        "cod_amount": 399,
        "customer": { "name": "Kavya Sharma", "phone": "9167021521", "preferred_language": null },
        "address": { "line1": "108, Civil Lines", "city": "Mumbai", "pincode": "400013" },
        "items": [{ "sku": "SKU8413", "name": "Kurta", "qty": 1 }]
      }
    ],
    "page": 1,
    "per_page": 2,
    "total": 2000,
    "next_page": 2
  }
  ```
- End of pagination: `next_page` is `null`.

### Get Shipment & Timeline
- `GET /v1/shipments/{awb}`
- Response (`200`, open NDR):
  ```json
  {
    "awb": "DLV29BE100000",
    "brand": "Wakefit",
    "status": "NDR",
    "payment_mode": "COD",
    "cod_amount": 399,
    "address": { "line1": "108, Civil Lines", "city": "Mumbai", "pincode": "400013" },
    "next_attempt": null,
    "opted_out": false,
    "timeline": [
      { "at": "2026-12-18T02:16:14.662Z", "event": "DELIVERY_FAILED", "detail": "CUSTOMER_NOT_REACHABLE" }
    ]
  }
  ```

### Write-Back Endpoints (All accept `Idempotency-Key` header)
| Action | Method & Path | Request Body |
| --- | --- | --- |
| Re-attempt | `POST /v1/shipments/{awb}/reattempt` | `{"date":"YYYY-MM-DD","slot":"morning\|afternoon\|evening","note":"..."}` |
| Address update | `POST /v1/shipments/{awb}/address` | `{"line1":"...","landmark":"...","city":"...","pincode":"..."}` |
| Prepaid switch | `POST /v1/shipments/{awb}/payment-mode` | `{"mode":"prepaid"}` |
| RTO | `POST /v1/shipments/{awb}/rto` | `{"reason":"..."}` |
| Opt-out (`STOP`) | `POST /v1/shipments/{awb}/opt-out` | `{}` |

- **Re-attempt date rule:** Today to +3 days (IST), **never Sunday**.

### Verified Idempotency & Read-Back Behavior (Live Probe)
Tested on synthetic NDR (`POST /v1/sandbox/ndr` → `201`, `DLVS8CA0ADDC`):
- Call #1 `POST /v1/shipments/{awb}/reattempt` with `Idempotency-Key: <sha256>` → `200`:
  ```json
  {
    "awb": "DLVS8CA0ADDC",
    "status": "REATTEMPT_SCHEDULED",
    "next_attempt": {"date": "2026-12-22", "slot": "evening"},
    "address": {"line1": "108, Civil Lines", "city": "Mumbai", "pincode": "400013"},
    "payment_mode": "COD",
    "payment_link": null,
    "opted_out": false
  }
  ```
- Call #2 with **same payload and same `Idempotency-Key`** → `200` with identical response.
- Read-back `GET /v1/shipments/{awb}` → `timeline` contains **exactly 1** `REATTEMPT_SCHEDULED` entry (`"2026-12-22 evening: probe-idempotency"`).
- **Idempotency key formula (locked):** `sha256(f"{awb}|{attempt_no}|{seq}|{action}|{canonical_json_payload}")`.

### Pincode Serviceability
- `GET /v1/pincodes/{pincode}`
- Live verified responses (`200` in all cases):
  - Serviceable (`560038`): `{"pincode": "560038", "valid": true, "serviceable": true}`
  - Unserviceable (`999999`): `{"pincode": "999999", "valid": true, "serviceable": false}`
  - Invalid length (`12345`): `{"pincode": "12345", "valid": false, "serviceable": false}`

### Webhooks & Sandbox Test Seeding
- `POST /v1/webhooks` with `{"url": "<https-callback>"}` — receives `ndr.created` events (poll anyway because webhooks can drop events).
- `POST /v1/sandbox/ndr` with `{"reason_code", "language", "customer_name"}` — creates a fresh NDR (`201`) for safe testing without mutating the 2,000 seeded rows.
