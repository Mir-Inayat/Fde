# Dellivery NDR Rescue

AI-powered Non-Delivery Report (NDR) rescue system for Indian D2C COD shipments, built for **India AI Open Round 2 (Forward Deployed Engineer Build)**.

Reaches failed Attempt-1 COD customers in **English, Hinglish, Hindi (Devanagari), and Tamil script**, resolves the delivery issue through a **deterministic state machine**, masks all PII before any LLM call, and writes verified outcomes back to the **Mock TMS Sandbox** idempotently under dropped-response faults.

## Architecture at a Glance
`TMS (poller + webhook) -> Dual-Layer PII Firewall -> Structured LLM NLU -> Deterministic NDR State Machine & Output Linter -> Idempotent Write Ledger (Read-Before-Retry) -> Ops Console + WhatsApp Simulator + Browser Voice Bonus`

See [ARCHITECTURE.md](ARCHITECTURE.md), [docs/discovery.md](docs/discovery.md), and [docs/tms_api_contract.md](docs/tms_api_contract.md) for full details.

## Key Capabilities
- **Mandatory Eval Hooks (`ENABLE_EVAL_HOOKS=true`):**
  - `POST /api/eval/conversations` with `{"awb", "tms_api_key"}` → `{"conversation_id", "messages": [{"text"}]}`
  - `POST /api/eval/conversations/{id}/messages` with `{"text"}` → synchronous TMS write-back → `{"messages": [{"text"}]}`
- **Idempotent TMS Write-Back (`write_ledger`):** Per-AWB `asyncio.Lock`, deterministic `Idempotency-Key` (`sha256(awb|attempt_no|seq|action|canonical_payload)`), `PENDING → UNKNOWN → CONFIRMED` with **read-before-retry** reconciliation, shared 27 RPM sliding-window rate limiter honoring `Retry-After`.
- **Dual-Layer PII Firewall:** Per-conversation Fernet-encrypted `pii_vault`, Indic-digit normalization (Devanagari/Tamil → ASCII), regex scrubbing (phone/email/UPI), local inbound address extraction (`<NEW_ADDRESS>`, `<NEW_LANDMARK>`), and redacting `logging.Filter`.
- **Safety & Policy Guardrails:** Exact `STOP` opt-out (`POST /v1/shipments/{awb}/opt-out`) vs. nuanced `"stop wasting my time"` (`abuse`, no write-back), no Sunday re-attempts (IST today..+3), 6-digit pincode validation + SQLite cache, hard output linter blocking discount/refund promises, 1 reminder then `OPS_HANDOFF` (never auto-RTO), atomic `(owner, epoch)` human takeover.
- **Ops Control Tower + WhatsApp Simulator + Voice Fallback:** React/Vite/Tailwind dark-mode UI served directly by FastAPI, including push-to-talk browser voice fallback wired to the exact same state machine and write ledger.
- **G1 Eval Harness & G2 Brand Configs:** 328-case harness (200 tune / 100 holdout + 28 adversarial cases) + per-brand YAML/DB configs for all 10 Pilot Pack brands.

## Quick Start

### 1. Environment
```bash
cp .env.example .env
# Set TMS_BASE_URL, TMS_API_KEY, GEMINI_API_KEY / SARVAM_API_KEY, FERNET_KEY
```

### 2. Backend
```bash
python3 -m venv backend/.venv
backend/.venv/bin/pip install -r backend/requirements.txt sarvamai
PYTHONPATH=backend backend/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

### 3. Frontend
```bash
npm --prefix frontend install
npm --prefix frontend run build
# FastAPI automatically serves frontend/dist at /
```

### 4. Tests & Eval Harness
```bash
PYTHONPATH=backend backend/.venv/bin/pytest backend/tests -v
PYTHONPATH=backend backend/.venv/bin/python eval/run_eval.py --provider fallback
```

## Latest Verification Results
- **Backend tests:** `21 / 21 passed` (TMS reliability, PII canary & NLU, engine & eval API)
- **Eval harness (328 cases, offline fallback):**
  - Overall Accuracy: **`91.2%`** (Tune `90.0%`, Holdout `91.0%`, Adversarial **`100.0%`**)
  - PII Canary Leaks: **`0`** | Refund Promises: **`0`** | Sunday Accepted: **`0`**
  - Per-language: `en` `95.1%`, `hi` `92.0%`, `hinglish` `92.8%`, `ta` `79.6%`
- **Live TMS smoke test:** Synthetic NDR `DLVSF27E336B` → `/api/eval/conversations` + `/messages` → `GET /v1/shipments/DLVSF27E336B` confirmed `REATTEMPT_SCHEDULED` with **1** timeline entry.

## UI & Control Tower Preview

> Recorded walkthrough: [`docs/demo/ndr_rescue_qa_walkthrough.webm`](docs/demo/ndr_rescue_qa_walkthrough.webm) (1440×900, live Neon PostgreSQL + `sarvam-105b` + Mock TMS Sandbox).

### 1. Ops Control Tower (KPI Strip, Filters & Live NDR Queue)
![Ops Control Tower](docs/screenshots/01_ops_control_tower.png)

### 2. Shipment Drawer (Masked Transcript, Take Over, Timeline & Write Ledger)
![Ops Drawer Takeover and Write Ledger](docs/screenshots/02_ops_drawer_takeover_ledger.png)

### 3. Push-to-Talk Voice Fallback Modal (Bonus)
![Voice Fallback Modal](docs/screenshots/03_voice_fallback_modal.png)

### 4. WhatsApp Customer Simulator & Live Zero-PII Firewall Inspector
![WhatsApp Simulator and PII Firewall](docs/screenshots/04_whatsapp_simulator_pii.png)

### 5. Brand Policies & 328-Case Eval Scorecard (Confusion Matrix)
![Brands and Eval Scorecard](docs/screenshots/05_brands_and_eval.png)

## Feature Status
| Requirement | Status | Evidence |
| --- | --- | --- |
| **M1** Discovery note (`docs/discovery.md`, max 2 pages) | Done | `docs/discovery.md` |
| **M2** TMS client (retries, backoff, 27 RPM limiter, pagination, idempotent writes) | Done | `backend/app/tms/*`, `test_tms_reliability.py` |
| **M3** Multilingual conversation agent (EN / Hinglish / HI / TA, slot/address/PIN/prepaid/confirm/reminder/refusal) | Done | `backend/app/engine/*`, `eval/results.json` |
| **M4** TMS write-back + full per-shipment timeline | Done | Verified live against Mock TMS (`DLVS3499BFC5`) |
| **M5** Ops console (filters, conversation view, atomic human takeover, metrics) | Done | Live React/Vite/Tailwind UI (desktop + mobile) |
| **M6** Safety (zero-PII firewall, output linter, `STOP` opt-out) | Done | `0` PII leaks, `0` refund promises, `100%` STOP recall |
| **G1** Eval harness on 300 sample conversations + ₹/rescued shipment | Done | `eval/run_eval.py` (328 cases incl. 28 adversarial) |
| **G2** Per-brand config (tone, allowed actions, languages) | Done | `data/brand_configs.yaml` + DB CRUD |
| **Bonus** Voice fallback modal, pincode serviceability check, native HI/TA script replies | Done | `backend/app/voice/routes.py`, `VoiceModal.tsx` |

## Test Access / Demo Flow
- No login required on the live demo URL (`https://ndr-rescue-production.up.railway.app`).
- Open **WhatsApp Simulator** → click **`+ New Sandbox NDR`** to spin up a fresh shipment and chat live in EN / Hinglish / HI / TA while inspecting the **PII Firewall Inspector**.
- Automated eval hooks enabled via `ENABLE_EVAL_HOOKS=true`: `POST /api/eval/conversations` and `POST /api/eval/conversations/{id}/messages`.

## AI Usage Log
- **Architecture & Scaffolding:** Used Antigravity AI coding assistant to draft boilerplate, parallel module implementations, and Playwright Visual QA scripts under strict human-specified constraints (`LLM = NLU JSON only`, `write_ledger` read-before-retry, zero-PII firewall).
- **Live Verification & Debugging:** All bugs caught via tests and live probes (Gemini `2.0-flash` 404 → `2.5-flash`, Sarvam `sarvam-105b-conversations` → `sarvam-105b`, Neon PostgreSQL FK insertion order, duplicate FastAPI router prefixes, frontend `write_ledger` vs `ledger` normalization, React Error #31 timeline object rendering, and `masked_text` inspector field) were verified directly against live endpoints and rebuilt.
