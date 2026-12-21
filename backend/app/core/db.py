from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Optional

import aiosqlite

from app.core.config import get_settings

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS shipments (
    tenant_key_hash TEXT NOT NULL,
    awb TEXT NOT NULL,
    ndr_id TEXT,
    brand TEXT,
    attempt_no INTEGER NOT NULL DEFAULT 1,
    reason_code TEXT NOT NULL,
    courier_remark TEXT,
    status TEXT NOT NULL DEFAULT 'NDR_OPEN',
    payment_mode TEXT DEFAULT 'COD',
    cod_amount REAL DEFAULT 0,
    preferred_language TEXT,
    pincode TEXT,
    city TEXT,
    payment_link TEXT,
    opted_out INTEGER NOT NULL DEFAULT 0,
    raw_tms_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_key_hash, awb)
);

CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    tenant_key_hash TEXT NOT NULL,
    awb TEXT NOT NULL,
    tms_api_key_enc BLOB NOT NULL,
    channel TEXT NOT NULL DEFAULT 'web_chat',
    state TEXT NOT NULL DEFAULT 'OPEN',
    owner TEXT NOT NULL DEFAULT 'bot',
    epoch INTEGER NOT NULL DEFAULT 0,
    active_lang TEXT NOT NULL DEFAULT 'en',
    active_script TEXT NOT NULL DEFAULT 'latin',
    reminder_count INTEGER NOT NULL DEFAULT 0,
    pending_action_json TEXT,
    pending_address_json TEXT,
    seq INTEGER NOT NULL DEFAULT 1,
    low_confidence_count INTEGER NOT NULL DEFAULT 0,
    resolved_action TEXT,
    resolved_at TEXT,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    cost_inr REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (tenant_key_hash, awb) REFERENCES shipments(tenant_key_hash, awb)
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    masked_text TEXT,
    nlu_json TEXT,
    epoch_at_write INTEGER,
    latency_ms INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id)
);

CREATE TABLE IF NOT EXISTS write_ledger (
    idempotency_key TEXT PRIMARY KEY,
    tenant_key_hash TEXT NOT NULL,
    awb TEXT NOT NULL,
    attempt_no INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    action TEXT NOT NULL,
    canonical_payload TEXT NOT NULL,
    status TEXT NOT NULL,
    http_status INTEGER,
    attempts INTEGER NOT NULL DEFAULT 0,
    response_json TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pii_vault (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    token TEXT NOT NULL,
    category TEXT NOT NULL,
    ciphertext BLOB NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(conversation_id, token),
    FOREIGN KEY (conversation_id) REFERENCES conversations(id)
);

CREATE TABLE IF NOT EXISTS shipment_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_key_hash TEXT NOT NULL,
    awb TEXT NOT NULL,
    event_type TEXT NOT NULL,
    detail_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pincode_cache (
    pincode TEXT PRIMARY KEY,
    valid INTEGER NOT NULL,
    serviceable INTEGER NOT NULL,
    response_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS brand_configs (
    brand_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    tone TEXT NOT NULL DEFAULT 'warm',
    allowed_actions_json TEXT NOT NULL,
    languages_json TEXT NOT NULL,
    default_language TEXT NOT NULL DEFAULT 'en',
    config_yaml TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS poller_state (
    tenant_key_hash TEXT PRIMARY KEY,
    last_page INTEGER NOT NULL DEFAULT 1,
    last_polled_at TEXT,
    total_ingested INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_shipments_status ON shipments(status);
CREATE INDEX IF NOT EXISTS idx_shipments_reason ON shipments(reason_code);
CREATE INDEX IF NOT EXISTS idx_conversations_awb ON conversations(tenant_key_hash, awb);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id);
CREATE INDEX IF NOT EXISTS idx_events_awb ON shipment_events(tenant_key_hash, awb);
CREATE INDEX IF NOT EXISTS idx_ledger_status ON write_ledger(status);
CREATE INDEX IF NOT EXISTS idx_ledger_awb ON write_ledger(tenant_key_hash, awb);
"""


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256((api_key or "").encode("utf-8")).hexdigest()[:24]


async def connect_db(db_path: Optional[Path] = None) -> aiosqlite.Connection:
    path = Path(db_path) if db_path else get_settings().resolved_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = await aiosqlite.connect(str(path))
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA journal_mode=WAL;")
    await conn.execute("PRAGMA foreign_keys=ON;")
    await conn.execute("PRAGMA busy_timeout=5000;")
    return conn


async def init_db(db_path: Optional[Path] = None) -> Path:
    path = Path(db_path) if db_path else get_settings().resolved_db_path()
    conn = await connect_db(path)
    try:
        await conn.executescript(SCHEMA_SQL)
        await conn.commit()
    finally:
        await conn.close()
    return path
