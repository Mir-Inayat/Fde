from __future__ import annotations

from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet
from pydantic_settings import BaseSettings, SettingsConfigDict


def _project_root() -> Path:
    return Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(_project_root() / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    TMS_BASE_URL: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    TMS_API_KEY: str = ""
    LLM_PROVIDER: str = "gemini"
    GEMINI_API_KEY: str = ""
    SARVAM_API_KEY: str = ""
    FERNET_KEY: Optional[str] = None
    ENABLE_EVAL_HOOKS: bool = True
    AUTO_SYNC_INITIAL_NDRS: bool = True
    TMS_RATE_LIMIT_RPM: int = 27
    DATABASE_URL: str = ""
    DB_PATH: str = "backend/data/ndr.db"
    AVG_RTO_COST_INR: float = 175.0
    EVAL_SYNC_DEADLINE_SEC: float = 25.0

    def is_postgres(self) -> bool:
        url = (self.DATABASE_URL or "").strip().lower()
        return url.startswith("postgresql://") or url.startswith("postgres://") or url.startswith("postgresql+asyncpg://")

    def db_backend(self) -> str:
        return "postgres" if self.is_postgres() else "sqlite"

    def normalized_postgres_url(self) -> str:
        import urllib.parse

        url = (self.DATABASE_URL or "").strip()
        if not url:
            return url
        p = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(p.query)
        qs.pop("sslmode", None)
        qs.pop("channel_binding", None)
        new_q = urllib.parse.urlencode(qs, doseq=True)
        return urllib.parse.urlunparse(("postgresql+asyncpg", p.netloc, p.path, p.params, new_q, p.fragment))

    def raw_asyncpg_dsn(self) -> str:
        return self.normalized_postgres_url().replace("postgresql+asyncpg://", "postgresql://", 1)

    def resolved_db_path(self) -> Path:
        p = Path(self.DB_PATH)
        if not p.is_absolute():
            p = _project_root() / p
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def get_fernet_key(self) -> bytes:
        if self.FERNET_KEY:
            return self.FERNET_KEY.encode("utf-8")
        # Dev fallback only; never hardcode a static key.
        generated = Fernet.generate_key()
        self.FERNET_KEY = generated.decode("utf-8")
        return generated

    def project_root(self) -> Path:
        return _project_root()


_settings: Optional[Settings] = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reset_settings_cache() -> None:
    global _settings
    _settings = None
