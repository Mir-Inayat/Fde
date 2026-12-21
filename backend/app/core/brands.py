from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Optional

import yaml

from app.core.config import get_settings
from app.core.db import connect_db
from app.core.schemas import BrandConfig


def slugify_brand(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "default").strip().lower()).strip("-") or "default"


def load_yaml_brands(path: Optional[Path] = None) -> list[BrandConfig]:
    yaml_path = path or (get_settings().project_root() / "data" / "brand_configs.yaml")
    if not yaml_path.exists():
        return []
    raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
    return [BrandConfig.model_validate(item) for item in raw.get("brands", [])]


async def seed_brand_configs(db_path: Optional[Path] = None) -> int:
    brands = load_yaml_brands()
    if not brands:
        return 0
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    conn = await connect_db(db_path)
    try:
        for b in brands:
            await conn.execute(
                """
                INSERT INTO brand_configs (
                    brand_id, display_name, tone, allowed_actions_json, languages_json,
                    default_language, config_yaml, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(brand_id) DO NOTHING
                """,
                (
                    b.brand_id,
                    b.display_name,
                    b.tone,
                    json.dumps(b.allowed_actions),
                    json.dumps(b.languages),
                    b.default_language,
                    yaml.safe_dump(b.model_dump(), sort_keys=False),
                    now,
                ),
            )
        await conn.commit()
    finally:
        await conn.close()
    return len(brands)


async def get_brand_config(brand_name_or_id: Optional[str], db_path: Optional[Path] = None) -> BrandConfig:
    slug = slugify_brand(brand_name_or_id or "")
    conn = await connect_db(db_path)
    try:
        cur = await conn.execute(
            "SELECT * FROM brand_configs WHERE brand_id = ? OR LOWER(display_name) = LOWER(?)",
            (slug, brand_name_or_id or ""),
        )
        row = await cur.fetchone()
        if row:
            return BrandConfig(
                brand_id=row["brand_id"],
                display_name=row["display_name"],
                tone=row["tone"],
                allowed_actions=json.loads(row["allowed_actions_json"]),
                languages=json.loads(row["languages_json"]),
                default_language=row["default_language"],
            )
    finally:
        await conn.close()
    return BrandConfig(brand_id=slug, display_name=brand_name_or_id or "Dellivery Partner")
