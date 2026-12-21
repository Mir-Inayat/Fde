from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings
from app.core.logging_filter import normalize_indic_digits, register_sensitive_values

_INIT_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS pii_vault (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    token TEXT NOT NULL,
    category TEXT NOT NULL,
    ciphertext BLOB NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(conversation_id, token)
);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class PIIVault:
    """Fernet-encrypted vault for per-conversation PII tokens (Neon Postgres or SQLite)."""

    def __init__(
        self,
        db_path: Optional[str | Path] = None,
        fernet_key: Optional[str | bytes] = None,
    ) -> None:
        settings = get_settings()
        self._use_pg = db_path is None and settings.is_postgres()
        self._pg_dsn = settings.DATABASE_URL if self._use_pg else ""

        if db_path is None:
            resolved = settings.resolved_db_path()
        else:
            resolved = Path(db_path)
        if not self._use_pg:
            resolved.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = resolved

        if fernet_key is None:
            key_bytes = settings.get_fernet_key()
        elif isinstance(fernet_key, str):
            key_bytes = fernet_key.encode("utf-8")
        else:
            key_bytes = fernet_key
        self._fernet = Fernet(key_bytes)

        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _connect_pg(self):
        import psycopg2

        return psycopg2.connect(self._pg_dsn, connect_timeout=15)

    def _ensure_schema(self) -> None:
        if self._use_pg:
            conn = self._connect_pg()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS pii_vault (
                            id BIGSERIAL PRIMARY KEY,
                            conversation_id TEXT NOT NULL,
                            token TEXT NOT NULL,
                            category TEXT NOT NULL,
                            ciphertext BYTEA NOT NULL,
                            created_at TEXT NOT NULL,
                            UNIQUE(conversation_id, token)
                        )
                        """
                    )
                conn.commit()
            finally:
                conn.close()
            return

        conn = self._connect()
        try:
            conn.execute(_INIT_TABLE_SQL)
            conn.commit()
        finally:
            conn.close()

    def store(
        self,
        conversation_id: str,
        token: str,
        category: str,
        raw_value: str,
    ) -> None:
        if not raw_value or not raw_value.strip():
            return
        cleaned = raw_value.strip()
        ciphertext = self._fernet.encrypt(cleaned.encode("utf-8"))
        now = _now_iso()

        if self._use_pg:
            conn = self._connect_pg()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO pii_vault (conversation_id, token, category, ciphertext, created_at)
                        VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT(conversation_id, token) DO UPDATE SET
                            category = EXCLUDED.category,
                            ciphertext = EXCLUDED.ciphertext,
                            created_at = EXCLUDED.created_at
                        """,
                        (conversation_id, token, category, ciphertext, now),
                    )
                conn.commit()
            finally:
                conn.close()
        else:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO pii_vault (conversation_id, token, category, ciphertext, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(conversation_id, token) DO UPDATE SET
                        category = excluded.category,
                        ciphertext = excluded.ciphertext,
                        created_at = excluded.created_at
                    """,
                    (conversation_id, token, category, ciphertext, now),
                )
                conn.commit()
            finally:
                conn.close()

        to_register = [cleaned]
        normalized = normalize_indic_digits(cleaned)
        if normalized != cleaned:
            to_register.append(normalized)
        register_sensitive_values(to_register)

    def reveal(self, conversation_id: str, token: str) -> Optional[str]:
        if self._use_pg:
            conn = self._connect_pg()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT ciphertext FROM pii_vault WHERE conversation_id = %s AND token = %s",
                        (conversation_id, token),
                    )
                    row = cur.fetchone()
            finally:
                conn.close()
            if row is None:
                return None
            raw_ct = bytes(row[0]) if isinstance(row[0], memoryview) else row[0]
        else:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT ciphertext FROM pii_vault WHERE conversation_id = ? AND token = ?",
                    (conversation_id, token),
                ).fetchone()
            finally:
                conn.close()
            if row is None:
                return None
            raw_ct = row["ciphertext"]

        try:
            return self._fernet.decrypt(raw_ct).decode("utf-8")
        except (InvalidToken, ValueError):
            return None

    def get_all_tokens(self, conversation_id: str) -> dict[str, str]:
        if self._use_pg:
            conn = self._connect_pg()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT token, ciphertext FROM pii_vault WHERE conversation_id = %s ORDER BY id ASC",
                        (conversation_id,),
                    )
                    rows = [(r[0], bytes(r[1]) if isinstance(r[1], memoryview) else r[1]) for r in cur.fetchall()]
            finally:
                conn.close()
        else:
            conn = self._connect()
            try:
                raw_rows = conn.execute(
                    "SELECT token, ciphertext FROM pii_vault WHERE conversation_id = ? ORDER BY id ASC",
                    (conversation_id,),
                ).fetchall()
                rows = [(r["token"], r["ciphertext"]) for r in raw_rows]
            finally:
                conn.close()

        result: dict[str, str] = {}
        for tok, ct in rows:
            try:
                result[tok] = self._fernet.decrypt(ct).decode("utf-8")
            except (InvalidToken, ValueError):
                continue
        return result

    def render_placeholders(self, conversation_id: str, text: str) -> str:
        """Replace placeholder tokens back to raw customer values for outbound replies only."""
        if not text:
            return text
        tokens = self.get_all_tokens(conversation_id)
        if not tokens:
            return text

        out = text
        for token in sorted(tokens.keys(), key=len, reverse=True):
            if token in out:
                out = out.replace(token, tokens[token])
        return out
