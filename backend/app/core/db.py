from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar

import aiosqlite
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings

logger = logging.getLogger(__name__)
T = TypeVar("T")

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

# Equivalent DDL for Neon PostgreSQL (asyncpg)
PG_SCHEMA_STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS shipments (
        tenant_key_hash TEXT NOT NULL,
        awb TEXT NOT NULL,
        ndr_id TEXT,
        brand TEXT,
        attempt_no INTEGER NOT NULL DEFAULT 1,
        reason_code TEXT NOT NULL,
        courier_remark TEXT,
        status TEXT NOT NULL DEFAULT 'NDR_OPEN',
        payment_mode TEXT DEFAULT 'COD',
        cod_amount DOUBLE PRECISION DEFAULT 0,
        preferred_language TEXT,
        pincode TEXT,
        city TEXT,
        payment_link TEXT,
        opted_out INTEGER NOT NULL DEFAULT 0,
        raw_tms_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (tenant_key_hash, awb)
    )""",
    """CREATE TABLE IF NOT EXISTS conversations (
        id TEXT PRIMARY KEY,
        tenant_key_hash TEXT NOT NULL,
        awb TEXT NOT NULL,
        tms_api_key_enc BYTEA NOT NULL,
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
        cost_inr DOUBLE PRECISION NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY (tenant_key_hash, awb) REFERENCES shipments(tenant_key_hash, awb)
    )""",
    """CREATE TABLE IF NOT EXISTS messages (
        id BIGSERIAL PRIMARY KEY,
        conversation_id TEXT NOT NULL,
        role TEXT NOT NULL,
        text TEXT NOT NULL,
        masked_text TEXT,
        nlu_json TEXT,
        epoch_at_write INTEGER,
        latency_ms INTEGER,
        created_at TEXT NOT NULL,
        FOREIGN KEY (conversation_id) REFERENCES conversations(id)
    )""",
    """CREATE TABLE IF NOT EXISTS write_ledger (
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
    )""",
    """CREATE TABLE IF NOT EXISTS pii_vault (
        id BIGSERIAL PRIMARY KEY,
        conversation_id TEXT NOT NULL,
        token TEXT NOT NULL,
        category TEXT NOT NULL,
        ciphertext BYTEA NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(conversation_id, token),
        FOREIGN KEY (conversation_id) REFERENCES conversations(id)
    )""",
    """CREATE TABLE IF NOT EXISTS shipment_events (
        id BIGSERIAL PRIMARY KEY,
        tenant_key_hash TEXT NOT NULL,
        awb TEXT NOT NULL,
        event_type TEXT NOT NULL,
        detail_json TEXT,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS pincode_cache (
        pincode TEXT PRIMARY KEY,
        valid INTEGER NOT NULL,
        serviceable INTEGER NOT NULL,
        response_json TEXT NOT NULL,
        fetched_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS brand_configs (
        brand_id TEXT PRIMARY KEY,
        display_name TEXT NOT NULL,
        tone TEXT NOT NULL DEFAULT 'warm',
        allowed_actions_json TEXT NOT NULL,
        languages_json TEXT NOT NULL,
        default_language TEXT NOT NULL DEFAULT 'en',
        config_yaml TEXT,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS poller_state (
        tenant_key_hash TEXT PRIMARY KEY,
        last_page INTEGER NOT NULL DEFAULT 1,
        last_polled_at TEXT,
        total_ingested INTEGER NOT NULL DEFAULT 0
    )""",
    "CREATE INDEX IF NOT EXISTS idx_shipments_status ON shipments(status)",
    "CREATE INDEX IF NOT EXISTS idx_shipments_reason ON shipments(reason_code)",
    "CREATE INDEX IF NOT EXISTS idx_conversations_awb ON conversations(tenant_key_hash, awb)",
    "CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id)",
    "CREATE INDEX IF NOT EXISTS idx_events_awb ON shipment_events(tenant_key_hash, awb)",
    "CREATE INDEX IF NOT EXISTS idx_ledger_status ON write_ledger(status)",
    "CREATE INDEX IF NOT EXISTS idx_ledger_awb ON write_ledger(tenant_key_hash, awb)",
]

_pg_engine: Optional[AsyncEngine] = None


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256((api_key or "").encode("utf-8")).hexdigest()[:24]


def get_pg_engine() -> AsyncEngine:
    """Create/return pooled async SQLAlchemy engine configured for Neon PostgreSQL."""
    global _pg_engine
    if _pg_engine is None:
        settings = get_settings()
        url = settings.normalized_postgres_url()
        connect_args: dict[str, Any] = {}
        if "localhost" not in url and "127.0.0.1" not in url:
            connect_args["ssl"] = "require"
        _pg_engine = create_async_engine(
            url,
            pool_pre_ping=True,
            pool_recycle=240,
            pool_size=5,
            max_overflow=5,
            connect_args=connect_args,
        )
    return _pg_engine


async def with_pg_retry(fn: Callable[[], Any]) -> Any:
    """1-retry wrapper for Neon scale-to-zero idle disconnects."""
    try:
        return await fn()
    except (OSError, ConnectionError, asyncio.TimeoutError) as exc:
        logger.warning("Transient Postgres disconnect (%s); retrying once", type(exc).__name__)
        await asyncio.sleep(0.25)
        return await fn()


def for_update_clause(db_path: Optional[Path] = None) -> str:
    """Use SELECT ... FOR UPDATE on PostgreSQL; empty string on SQLite."""
    if db_path is None and get_settings().is_postgres():
        return " FOR UPDATE"
    return ""


def _translate_qmarks(sql: str) -> str:
    """Translate SQLite '?' placeholders to asyncpg '$1, $2, ...' outside single-quoted literals."""
    out: list[str] = []
    in_single = False
    idx = 0
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_single and i + 1 < n and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_single = not in_single
        elif ch == "?" and not in_single:
            idx += 1
            out.append(f"${idx}")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


class _PgCompatRow:
    """Minimal sqlite3.Row-compatible wrapper around an asyncpg.Record."""

    def __init__(self, record: Any) -> None:
        self._record = record
        self._keys = list(record.keys())

    def __getitem__(self, key: Any) -> Any:
        val = self._record[key]
        if isinstance(val, memoryview):
            return bytes(val)
        return val

    def keys(self) -> list[str]:
        return self._keys

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return self[key]
        except (KeyError, IndexError):
            return default

    def __iter__(self):
        return iter(self[k] for k in self._keys)

    def __len__(self) -> int:
        return len(self._keys)


class _PgCompatCursor:
    def __init__(self, rows: list[_PgCompatRow], rowcount: int = 0) -> None:
        self._rows = rows
        self._pos = 0
        self.rowcount = rowcount

    async def fetchone(self) -> Optional[_PgCompatRow]:
        if self._pos >= len(self._rows):
            return None
        row = self._rows[self._pos]
        self._pos += 1
        return row

    async def fetchall(self) -> list[_PgCompatRow]:
        if self._pos == 0:
            self._pos = len(self._rows)
            return list(self._rows)
        rem = self._rows[self._pos :]
        self._pos = len(self._rows)
        return rem


class _PgCompatConnection:
    """Drop-in async adapter exposing aiosqlite-like execute/commit/close over asyncpg."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn
        self._tx = None
        self.row_factory: Any = None

    async def _ensure_tx(self) -> None:
        if self._tx is None:
            self._tx = self._conn.transaction()
            await self._tx.start()

    async def execute(self, sql: str, params: Any = ()) -> _PgCompatCursor:
        stripped = sql.strip()
        upper = stripped.upper()
        if upper.startswith("PRAGMA "):
            return _PgCompatCursor([], 0)
        if upper in ("BEGIN", "BEGIN IMMEDIATE", "BEGIN TRANSACTION"):
            await self._ensure_tx()
            return _PgCompatCursor([], 0)
        await self._ensure_tx()
        pg_sql = _translate_qmarks(stripped)
        args = tuple(params) if params is not None else ()
        is_query = upper.startswith("SELECT") or upper.startswith("WITH ") or " RETURNING " in upper
        if is_query:
            recs = await self._conn.fetch(pg_sql, *args)
            rows = [_PgCompatRow(r) for r in recs]
            return _PgCompatCursor(rows, len(rows))
        status = await self._conn.execute(pg_sql, *args)
        rc = 0
        if isinstance(status, str):
            parts = status.split()
            if parts and parts[-1].isdigit():
                rc = int(parts[-1])
        return _PgCompatCursor([], rc)

    async def commit(self) -> None:
        if self._tx is not None:
            tx = self._tx
            self._tx = None
            await tx.commit()

    async def rollback(self) -> None:
        if self._tx is not None:
            tx = self._tx
            self._tx = None
            await tx.rollback()

    async def close(self) -> None:
        if self._tx is not None:
            try:
                await self._tx.rollback()
            except Exception:
                pass
            self._tx = None
        await self._conn.close()


async def connect_db(db_path: Optional[Path] = None) -> Any:
    settings = get_settings()
    if db_path is None and settings.is_postgres():
        import asyncpg

        dsn = settings.raw_asyncpg_dsn()
        ssl_mode: Any = "require" if ("localhost" not in dsn and "127.0.0.1" not in dsn) else None

        async def _open() -> _PgCompatConnection:
            raw = await asyncpg.connect(dsn, ssl=ssl_mode, timeout=15)
            return _PgCompatConnection(raw)

        return await with_pg_retry(_open)

    path = Path(db_path) if db_path else settings.resolved_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = await aiosqlite.connect(str(path))
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA journal_mode=WAL;")
    await conn.execute("PRAGMA foreign_keys=ON;")
    await conn.execute("PRAGMA busy_timeout=5000;")
    return conn


async def init_pg_db() -> None:
    engine = get_pg_engine()

    async def _run() -> None:
        async with engine.begin() as conn:
            for stmt in PG_SCHEMA_STATEMENTS:
                await conn.execute(text(stmt))

    await with_pg_retry(_run)


async def init_db(db_path: Optional[Path] = None) -> Path:
    settings = get_settings()
    if db_path is None and settings.is_postgres():
        await init_pg_db()
        logger.info("Initialized Neon PostgreSQL schema")
        return Path("postgres://neon")

    path = Path(db_path) if db_path else settings.resolved_db_path()
    conn = await connect_db(path)
    try:
        await conn.executescript(SCHEMA_SQL)
        await conn.commit()
    finally:
        await conn.close()
    return path
