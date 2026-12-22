# Architecture — Dellivery NDR Rescue

Single-process **FastAPI** (1 Uvicorn worker) + **SQLite (WAL mode)** + **React / Vite / Tailwind v4** frontend.

For the full SQLite table definitions and module table, see [docs/architecture.md](docs/architecture.md).

```mermaid
flowchart LR
    TMS["Mock TMS Sandbox<br/>(30 RPM, flaky 5xx)"] <-->|Poller + Webhook<br/>27 RPM Limiter| API["FastAPI (1 Worker)"]
    API --> PII["Dual-Layer PII Firewall<br/>(Fernet Vault + Regex)"]
    PII --> NLU["LLM NLU Only<br/>(Sarvam 105B -> Gemini 2.5)"]
    NLU --> SM["Deterministic State Machine<br/>& Output Linter"]
    SM --> Ledger["write_ledger<br/>(PENDING -> UNKNOWN -> CONFIRMED)"]
    Ledger -->|Idempotency-Key<br/>Read-Before-Retry| TMS
    SM <--> DB[("Neon PostgreSQL 18.7<br/>(SQLite WAL for local/tests)")]
    API <--> UI["React/Vite/Tailwind<br/>(Ops + WhatsApp + Voice)"]
    Eval["Automated Eval Hooks"] <-->|"/api/eval/*"| API
```

## Key Trade-offs
- **LLM for NLU only (not reply generation):** Trades slightly less free-form conversational flair for **zero refund/discount promise risk**, deterministic IST Sunday/window enforcement, and **~4–10 paise per rescued shipment**.
- **Single-process FastAPI (`--workers 1`) + per-AWB `asyncio.Lock`:** Eliminates distributed-lock complexity for a 5-day pilot while guaranteeing serialization; `write_ledger` + PostgreSQL `UNIQUE` keys + `Idempotency-Key` remain safe even if scaled horizontally later.
- **Dual-backend DB (Neon PostgreSQL + SQLite WAL):** Keeps local `pytest` and the 328-case eval harness fast and offline on SQLite while ensuring Railway production data survives container restarts on Neon.
- **Polling + Webhooks:** Karan noted webhooks drop events, so background paginated polling (`per_page=50`) guarantees no missed NDRs even when webhooks fail.

## Core Design Principles
1. **LLM = Structured NLU Only; Code = State Machine & Templates:**
   - The LLM never calls the TMS and never writes free-text customer replies.
   - Outputs strict English Pydantic JSON (`NLUResult`: `intent`, `lang`, `script`, `date_text`, `day_offset`, `slot`, `landmark_present`, `confidence`).
   - Python owns IST date validation (today..+3, never Sunday), confirmation gates, multilingual templates (`en`, `hinglish`, `hi`, `ta`), and the hard output linter blocking discount/refund promises.
2. **Idempotent Write-Back Under Lost-Response Faults:**
   - `write_ledger` stores `PENDING` before every TMS mutation using deterministic `Idempotency-Key = sha256(awb | attempt_no | seq | action | canonical_payload)`.
   - Per-AWB `asyncio.Lock` serializes concurrent mutations.
   - Timeout / dropped connection / `5xx` transitions to `UNKNOWN` (never `FAILED`) and reconciles via **read-before-retry** (`GET /v1/shipments/{awb}` first; if landed, mark `CONFIRMED`; if absent, retry with the exact same key).
   - Shared per-API-key sliding-window rate limiter (27 RPM, honoring `Retry-After`) prioritizes live eval/chat requests ahead of background polling.
3. **Dual-Layer PII Firewall:**
   - Per-conversation Fernet-encrypted `pii_vault` masks known TMS values (`<NAME_1>`, `<PHONE_1>`, `<ADDR_1>`).
   - Devanagari/Tamil digits are normalized to ASCII before regex masking of phones, emails, and UPI handles.
   - Inbound addresses are extracted locally and stored encrypted as `<NEW_ADDRESS>` / `<NEW_LANDMARK>` so raw PII never reaches LLM prompts or application logs.
   - `RedactingLogFilter` scrubs sensitive values from all log records.
4. **Atomic Human Takeover:**
   - Every conversation tracks `owner` (`bot` | `human`) and monotonic `epoch`.
   - Checked inside SQLite transactions before persisting any bot reply or executing any TMS write-back.
5. **Multi-Tenant Eval Isolation:**
   - `shipments` uses `PRIMARY KEY (tenant_key_hash, awb)`.
   - `conversations` stores Fernet-encrypted `tms_api_key_enc` so synchronous `/api/eval/conversations/{id}/messages` calls write back to the exact caller tenant sandbox.

## Directory Layout
```text
backend/
  app/
    core/      config.py, db.py, schemas.py, dates.py, brands.py, logging_filter.py
    tms/       rate_limiter.py, client.py, ledger.py, poller.py
    pii/       vault.py, masker.py
    nlu/       classifier.py
    engine/    templates.py, linter.py, state_machine.py
    api/       eval_routes.py, ops_routes.py, chat_routes.py
    voice/     routes.py
    main.py    FastAPI entry point + SPA static serving
  tests/       test_tms_reliability.py, test_pii_and_nlu.py, test_engine_and_eval_api.py
data/
  brand_configs.yaml
  pilot_pack/  dellivery_pack_v1.1.zip extracted assets
docs/
  discovery.md, tms_api_contract.md, architecture.md
eval/
  adversarial_cases.jsonl, run_eval.py, results.json, sarvam_check.py
frontend/
  src/         App.tsx, OpsConsole.tsx, WhatsAppSim.tsx, VoiceModal.tsx, BrandsAndEval.tsx, api.ts, types.ts
```
