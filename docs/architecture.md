# Dellivery NDR Rescue — Architecture Specification

## 1. System Overview
Single-process **FastAPI** backend (1 Uvicorn worker) + **SQLite (WAL mode)** + **React / Vite / Tailwind** frontend (WhatsApp-style Web Chat simulator + Ops Console + Browser push-to-talk Voice Bonus).

```mermaid
flowchart LR
    TMS["Mock TMS Sandbox"] <-->|Poller + Webhook<br/>27 RPM Limiter| Core["FastAPI (1 Worker)"]
    Core --> PII["Dual-Layer PII Firewall<br/>(Fernet Vault + Regex + Log Filter)"]
    PII --> NLU["LLM NLU Only<br/>(Strict JSON Schema)"]
    NLU --> SM["Deterministic State Machine<br/>& Output Linter"]
    SM --> Ledger["write_ledger<br/>(PENDING -> UNKNOWN -> CONFIRMED)"]
    Ledger -->|Idempotent Write-Back<br/>Read-Before-Retry| TMS
    SM <--> DB[("SQLite WAL")]
    Core <--> UI["React/Vite/Tailwind<br/>(Chat + Ops Console + Voice)"]
    Eval["Automated Eval Harness"] <-->|"/api/eval/*"| Core
```

---

## 2. Module Boundaries

| Path | Responsibility |
| --- | --- |
| `backend/app/core/` | Config (`pydantic-settings`), SQLite WAL connection & schema migrations, redacting `logging.Filter`, IST date utilities (today..+3, no Sundays, `parso`=+2), brand YAML loader. |
| `backend/app/tms/` | Async `httpx` TMS client, shared per-API-key sliding-window rate limiter (~27 RPM, `Retry-After`, priority queue), `write_ledger` coordinator with per-AWB lock & read-before-retry reconciliation, `pincode_cache` lookup. |
| `backend/app/pii/` | Per-conversation Fernet-encrypted `pii_vault`, deterministic TMS value masker (`<NAME_1>`, `<PHONE_1>`, `<ADDR_1>`), Indic-digit normalizer (Devanagari/Tamil -> ASCII) + regex scrubber, local inbound address capture (`<NEW_ADDRESS>`). |
| `backend/app/nlu/` | Provider-agnostic LLM client returning **strict English Pydantic JSON** (`intent`, `lang`, `script`, `date_text`, `slot`, `landmark_present`, `confidence`). Never sees raw PII; never calls TMS; never generates customer replies. |
| `backend/app/engine/` | Deterministic NDR state machine, confirmation gates, reviewed multilingual templates (English, Hinglish, Hindi Devanagari, Tamil script), hard output linter (blocks refund/discount promises), atomic `owner`/`epoch` guard. |
| `backend/app/api/` | FastAPI routes: `/api/eval/*` (exact mandatory contract behind `ENABLE_EVAL_HOOKS`), chat simulator endpoints, Ops Console endpoints (takeover, ledger viewer, shipment events), TMS webhook endpoint, brand config CRUD. |
| `backend/app/voice/` | Browser push-to-talk voice fallback endpoint (STT -> same state machine & write ledger -> TTS/text). |
| `eval/` | 300-chat eval harness (200 tune / 100 holdout + adversarial cases), zero-PII canary tests, ₹/rescued shipment economics calculator. |
| `frontend/` | Vite + React + Tailwind app: WhatsApp-style Customer Chat (with mic button) + Ops Console (NDR queue, takeover toggle, write ledger audit, metrics). |

---

## 3. SQLite Schema (WAL Mode)

All timestamps stored as UTC ISO-8601 strings; business date logic converts to `Asia/Kolkata` (IST).

### `shipments`
| Column | Type | Notes |
| --- | --- | --- |
| `awb` | `TEXT PRIMARY KEY` | Air Waybill number |
| `tenant_key_hash` | `TEXT NOT NULL` | SHA-256 of TMS API key (never store raw key in logs/exports) |
| `brand_id` | `TEXT` | Links to `brand_configs.brand_id` |
| `attempt_no` | `INTEGER NOT NULL` | Current delivery attempt count |
| `ndr_reason_code` | `TEXT NOT NULL` | Normalized NDR reason from TMS |
| `status` | `TEXT NOT NULL` | e.g., `NDR_OPEN`, `RESCHEDULED`, `ADDRESS_UPDATED`, `RTO_REQUESTED`, `PREPAID_SWITCH`, `OPS_HANDOFF`, `OPTED_OUT` |
| `preferred_language` | `TEXT` | Nullable; triggers fallback + per-turn detection |
| `pincode` | `TEXT` | Current delivery pincode |
| `raw_tms_json` | `TEXT NOT NULL` | Encrypted or scrubbed snapshot (align with PII vault policy) |
| `created_at` | `TEXT NOT NULL` | UTC ISO-8601 |
| `updated_at` | `TEXT NOT NULL` | UTC ISO-8601 |

### `conversations`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `TEXT PRIMARY KEY` | UUID |
| `awb` | `TEXT NOT NULL` | FK -> `shipments(awb)` |
| `state` | `TEXT NOT NULL` | Current state machine state |
| `owner` | `TEXT NOT NULL DEFAULT 'bot'` | `'bot'` or `'human'` |
| `epoch` | `INTEGER NOT NULL DEFAULT 0` | Monotonically incremented on every ownership takeover/release |
| `active_lang` | `TEXT NOT NULL DEFAULT 'en'` | `'en'`, `'hi'`, `'ta'`, `'hinglish'` |
| `active_script` | `TEXT NOT NULL DEFAULT 'latin'` | `'latin'`, `'devanagari'`, `'tamil'` |
| `reminder_count` | `INTEGER NOT NULL DEFAULT 0` | Max 1 reminder before `OPS_HANDOFF` |
| `pending_action_json` | `TEXT` | Staged choice awaiting confirmation gate |
| `seq` | `INTEGER NOT NULL DEFAULT 1` | Incremented **only** when customer changes confirmed choice |
| `created_at` | `TEXT NOT NULL` | UTC ISO-8601 |
| `updated_at` | `TEXT NOT NULL` | UTC ISO-8601 |

### `messages`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `INTEGER PRIMARY KEY AUTOINCREMENT` | Sequence order |
| `conversation_id` | `TEXT NOT NULL` | FK -> `conversations(id)` |
| `role` | `TEXT NOT NULL` | `'customer'`, `'bot'`, `'human_ops'`, `'system'` |
| `text` | `TEXT NOT NULL` | Rendered message text |
| `masked_text` | `TEXT` | PII-scrubbed text passed to NLU |
| `nlu_json` | `TEXT` | Strict English Pydantic NLU output JSON |
| `epoch_at_write` | `INTEGER` | Verified against `conversations.epoch` |
| `created_at` | `TEXT NOT NULL` | UTC ISO-8601 |

### `write_ledger`
| Column | Type | Notes |
| --- | --- | --- |
| `idempotency_key` | `TEXT PRIMARY KEY` | `sha256(awb \| attempt_no \| seq \| action \| canonical_payload)` |
| `awb` | `TEXT NOT NULL` | FK -> `shipments(awb)` |
| `attempt_no` | `INTEGER NOT NULL` | Delivery attempt number |
| `seq` | `INTEGER NOT NULL` | Choice revision sequence |
| `action` | `TEXT NOT NULL` | `reattempt`, `address_update`, `rto`, `prepaid`, `opt_out` |
| `canonical_payload` | `TEXT NOT NULL` | Sorted-key JSON payload |
| `status` | `TEXT NOT NULL` | `PENDING`, `UNKNOWN`, `CONFIRMED`, `REJECTED` |
| `http_status` | `INTEGER` | Last HTTP status observed |
| `attempts` | `INTEGER NOT NULL DEFAULT 0` | Number of write attempts |
| `last_error` | `TEXT` | Redacted error summary |
| `created_at` | `TEXT NOT NULL` | UTC ISO-8601 |
| `updated_at` | `TEXT NOT NULL` | UTC ISO-8601 |

### `pii_vault`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `INTEGER PRIMARY KEY AUTOINCREMENT` | Row ID |
| `conversation_id` | `TEXT NOT NULL` | FK -> `conversations(id)` |
| `token` | `TEXT NOT NULL` | e.g., `<NAME_1>`, `<PHONE_1>`, `<ADDR_1>`, `<NEW_ADDRESS>` |
| `category` | `TEXT NOT NULL` | `name`, `phone`, `address` |
| `ciphertext` | `BLOB NOT NULL` | Fernet-encrypted raw value |
| `created_at` | `TEXT NOT NULL` | UTC ISO-8601 |
| | | `UNIQUE(conversation_id, token)` |

### `shipment_events`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `INTEGER PRIMARY KEY AUTOINCREMENT` | Event ID |
| `awb` | `TEXT NOT NULL` | FK -> `shipments(awb)` |
| `event_type` | `TEXT NOT NULL` | `ndr_ingested`, `state_transition`, `write_pending`, `write_unknown`, `write_confirmed`, `reconciled`, `takeover`, `opt_out`, `reminder_sent`, `ops_handoff` |
| `detail_json` | `TEXT` | Redacted event metadata |
| `created_at` | `TEXT NOT NULL` | UTC ISO-8601 |

### `pincode_cache`
| Column | Type | Notes |
| --- | --- | --- |
| `pincode` | `TEXT PRIMARY KEY` | 6-digit Indian pincode |
| `serviceable` | `INTEGER NOT NULL` | 0 or 1 |
| `cod_available` | `INTEGER` | 0, 1, or NULL |
| `response_json` | `TEXT NOT NULL` | Cached TMS `/v1/pincodes/{pincode}` response |
| `fetched_at` | `TEXT NOT NULL` | UTC ISO-8601 (TTL checked by client) |

### `brand_configs`
| Column | Type | Notes |
| --- | --- | --- |
| `brand_id` | `TEXT PRIMARY KEY` | Brand slug |
| `display_name` | `TEXT NOT NULL` | Brand name shown in templates |
| `tone` | `TEXT NOT NULL DEFAULT 'warm'` | `warm`, `formal`, `concise` |
| `allowed_actions_json` | `TEXT NOT NULL` | JSON array of enabled actions |
| `languages_json` | `TEXT NOT NULL` | JSON array of enabled language codes |
| `config_yaml` | `TEXT` | Source YAML snapshot |
| `updated_at` | `TEXT NOT NULL` | UTC ISO-8601 |

---

## 4. Deterministic NDR State Machine

```mermaid
stateDiagram-v2
    [*] --> OPEN
    OPEN --> AWAITING_REPLY: send opening template
    AWAITING_REPLY --> REMINDER_SENT: no reply (once)
    REMINDER_SENT --> OPS_HANDOFF: still no reply (never auto-RTO)
    AWAITING_REPLY --> COLLECTING_SLOT: wants re-attempt (missing date/slot)
    AWAITING_REPLY --> COLLECTING_ADDRESS: wants address update
    AWAITING_REPLY --> CONFIRM_ACTION: valid re-attempt / address / RTO / prepaid
    COLLECTING_SLOT --> CONFIRM_ACTION: valid IST date (no Sun) + slot
    COLLECTING_ADDRESS --> CHECKING_PINCODE: 6-digit pincode extracted locally
    CHECKING_PINCODE --> CONFIRM_ACTION: serviceable
    CHECKING_PINCODE --> OPS_HANDOFF: unserviceable
    CONFIRM_ACTION --> WRITE_PENDING: customer confirms once
    CONFIRM_ACTION --> AWAITING_REPLY: customer changes choice (seq++)
    WRITE_PENDING --> RESOLVED: write_ledger CONFIRMED
    WRITE_PENDING --> UNKNOWN_RECONCILE: timeout / 5xx / dropped conn
    UNKNOWN_RECONCILE --> RESOLVED: GET confirms applied
    UNKNOWN_RECONCILE --> WRITE_PENDING: GET absent -> retry SAME key
    AWAITING_REPLY --> OPTED_OUT: exact standalone STOP / opt-out intent
    AWAITING_REPLY --> OPS_HANDOFF: abuse / repeated low confidence / escalation
    AWAITING_REPLY --> HUMAN_OWNED: ops takeover (epoch++)
    REMINDER_SENT --> HUMAN_OWNED: ops takeover (epoch++)
    CONFIRM_ACTION --> HUMAN_OWNED: ops takeover (epoch++)
```

### Invariants
1. **Atomic Takeover Guard:** Inside a SQLite transaction, re-read `(owner, epoch)` immediately before persisting any bot reply or executing any TMS write-back. If `owner != 'bot'` or `epoch != expected_epoch`, abort silently.
2. **Never Auto-RTO on Silence:** Exhausting the 1-reminder budget transitions exclusively to `OPS_HANDOFF`.
3. **Never-Ordered Guard:** `"I never ordered this"` transitions to `CONFIRM_ACTION (action=rto)` with non-argumentative confirmation copy; only writes `RTO` after explicit confirmation.
4. **Hard Output Linter:** Every rendered outbound message passes a regex/term linter blocking refund or discount promises before delivery.
