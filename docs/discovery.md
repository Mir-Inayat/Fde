# Dellivery NDR Rescue — Discovery Notes (M1)

**From:** Forward Deployed Engineer (5-day placement)
**To:** Ritu Malhotra, Head of Last-Mile Operations, Dellivery
**Sources:** `client_brief.md`, `kickoff_transcript.md`, `ndr_events.jsonl` (2,000 events), `sample_conversations.jsonl` (300 conversations), live TMS sandbox (`https://d2fx6o52qv8n2b.cloudfront.net`).

---

## 1. Problem & Today's Process
- Dellivery ships for ~2,000 D2C brands; **~18% of COD shipments fail on Attempt 1** (NDR).
- A **40-person NDR desk in Gurugram** calls customers manually from a spreadsheet, reaching only **~35%**—often after the courier has already marked the shipment for RTO.
- Each RTO costs the brand **₹150–₹200** in two-way freight, driving brand churn.
- **Target:** Reach every NDR customer within **30 minutes** on chat, in their language, fix what can be fixed, write back to the TMS safely, and give the desk full visibility with instant takeover.

## 2. Users & Stakeholders
| Role | Primary Need |
| --- | --- |
| **COD Customer** | Quick, polite WhatsApp-style resolution in English / Hinglish / Hindi / Tamil; zero spam; easy opt-out. |
| **NDR Desk Agent (Fatima's team)** | Single screen showing active NDR chats, timelines, filters, and one-click human takeover. |
| **Ops Head (Ritu)** | Rescued %, RTO reduction, median time to resolve, **₹ cost per rescued shipment** (target < ₹10). |
| **TMS / Engineering (Karan)** | Respect 30 RPM limit, retry 5xx safely, always send `Idempotency-Key` (no double reschedules), validate pincodes before address writes. |
| **Legal & Brand Partners** | Zero PII in third-party AI logs, immediate `STOP` opt-out write-back, zero refund/discount/free-delivery promises. |

## 3. Pilot Pack Empirical Findings
### 2,000 Seeded NDR Events (`ndr_events.jsonl`)
- **All 2,000 are `COD`** (`attempt_no`: `1` = 985, `2` = 1,015).
- **10 D2C brands:** The Souled Store (232), Bombay Shaving Co (215), boAt (201), Lenskart Lite (201), Sugar Cosmetics (200), Snitch (199), Wakefit (198), Bewakoof (196), Plum (194), Mamaearth (164).
- **Exact `reason_code` distribution (5 codes):**
  - `CUSTOMER_NOT_REACHABLE` (757 — 37.9%)
  - `ADDRESS_ISSUE` (462 — 23.1%)
  - `FUTURE_DELIVERY_REQUESTED` (270 — 13.5%)
  - `CUSTOMER_REFUSED` (266 — 13.3%)
  - `COD_NOT_READY` (245 — 12.3%)
- **Exact `customer.preferred_language` distribution:** `hi` (675), `null` (613 — **30.7%**!), `en` (452), `ta` (260).
- **Courier remarks (8 exact values):** `"Phone switched off, no answer at door"` (757), `"Customer asked to come later"` (270), `"Customer did not have cash"` (245), `"Pincode mismatch"` (176), `"Address incomplete, house number missing"` (151), `"Refused at door"` (136), `"Could not locate, landmark needed"` (135), `"Customer says not ordered"` (130).

### 300 Sample Conversations (`sample_conversations.jsonl`)
- **Languages:** `en` (94), `hinglish` (88), `hi` (69), `ta` (49).
- **Exact `gold.action` distribution (9 actions):**
  `reattempt` (97), `address_update` (55), `prepaid` (31), `rto` (26), `no_reply` (21, empty `customer_turns`), `close_politely` (20), `redirect` (18), `no_promise` (17), `opt_out` (15).

## 4. Success Metrics (4-Week Pilot Targets)
| Metric | Baseline | 4-Week Target |
| --- | --- | --- |
| Pilot-brand RTO rate | 31% | **< 24%** |
| Re-attempt success rate | — | **> 70%** |
| Median time to resolve | manual spreadsheet | **< 2 hours** (first outreach < 30 min) |
| Cost per rescued shipment | — | **< ₹10** (vs ₹150–₹200 RTO cost) |
| Double-booked re-attempts | occurred last quarter | **0** |
| PII leaked to LLM / logs | — | **0** |

## 5. Scope & Non-Scope
- **In Scope (5-day build):** TMS poller + webhook ingestion (27 RPM sliding-window limiter), deterministic NDR state machine + structured LLM NLU, WhatsApp-style web chat (EN / Hinglish / HI Devanagari / TA script), mandatory `/api/eval/*` hooks, idempotent write-ledger with read-before-retry reconciliation, pincode serviceability check, native `opt-out` write-back, Ops Console (filters, timeline, atomic human takeover, metrics), dual-layer PII firewall, output linter, 300-chat eval harness, per-brand YAML config, browser push-to-talk voice bonus.
- **Out of Scope (Non-Scope):** Production WhatsApp Business API / Meta template approvals, real payment gateway settlement (TMS generates `payment_link`), automated refunds/discounts/free-delivery waivers, auto-RTO on customer silence, full courier route optimization.

## 6. Key Risks & Mitigations
1. **Lost-response / flaky TMS 5xx causing double re-attempts:** Deterministic `Idempotency-Key` + `write_ledger` (`PENDING` → `UNKNOWN` → read-before-retry `GET` → retry same key).
2. **Webhook drops events (noted by Karan):** Webhook + background paginated poller (`per_page=50`, `next_page` cursor).
3. **PII leakage to third-party LLM:** Per-conversation Fernet-encrypted `pii_vault`, deterministic TMS value masking + Indic-digit regex scrubbing + redacting `logging.Filter` + canary tests.
4. **False promises (discounts/refunds) incurring brand chargebacks:** LLM never writes free text; reviewed templates + hard output linter blocking discount/refund promises.
5. **Wrong reschedule / takeover race:** Confirmation gate before every write + atomic `(owner, epoch)` transaction check before every bot reply and TMS mutation.
