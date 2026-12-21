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
    """SQLite-backed Fernet-encrypted vault for per-conversation PII tokens."""

    def __init__(
        self,
        db_path: Optional[str | Path] = None,
        fernet_key: Optional[str | bytes] = None,
    ) -> None:
        settings = get_settings()
        if db_path is None:
            resolved = settings.resolved_db_path()
        else:
            resolved = Path(db_path)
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

    def _ensure_schema(self) -> None:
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
        try:
            return self._fernet.decrypt(row["ciphertext"]).decode("utf-8")
        except (InvalidToken, ValueError):
            return None

    def get_all_tokens(self, conversation_id: str) -> dict[str, str]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT token, ciphertext FROM pii_vault WHERE conversation_id = ? ORDER BY id ASC",
                (conversation_id,),
            ).fetchall()
        finally:
            conn.close()

        result: dict[str, str] = {}
        for row in rows:
            try:
                result[row["token"]] = self._fernet.decrypt(row["ciphertext"]).decode("utf-8")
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
