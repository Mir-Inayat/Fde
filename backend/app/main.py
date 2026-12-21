from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.chat_routes import router as chat_router
from app.api.eval_routes import router as eval_router
from app.api.ops_routes import router as ops_router
from app.core.brands import seed_brand_configs
from app.core.config import get_settings
from app.core.db import connect_db, hash_api_key, init_db
from app.core.logging_filter import install_log_filter
from app.tms.client import TMSClient
from app.tms.ledger import WriteLedgerCoordinator
from app.tms.poller import upsert_ndr_event
from app.voice.routes import router as voice_router

install_log_filter()
logger = logging.getLogger(__name__)


async def _reconcile_on_startup() -> None:
    settings = get_settings()
    if not settings.TMS_API_KEY:
        return
    try:
        coordinator = WriteLedgerCoordinator()
        await coordinator.reconcile_on_startup()
    except Exception as exc:
        logger.warning("Startup reconciliation skipped or failed: %s", exc)


async def _hydrate_initial_ndrs() -> None:
    """Hydrate 1 page (per_page=25) on startup when shipments table is empty for default tenant."""
    settings = get_settings()
    if not settings.AUTO_SYNC_INITIAL_NDRS or not settings.TMS_API_KEY:
        return
    tenant_hash = hash_api_key(settings.TMS_API_KEY)
    try:
        conn = await connect_db()
        try:
            cur = await conn.execute(
                "SELECT COUNT(*) AS cnt FROM shipments WHERE tenant_key_hash = ?",
                (tenant_hash,),
            )
            row = await cur.fetchone()
            if row and int(row["cnt"]) > 0:
                return
        finally:
            await conn.close()

        client = TMSClient(base_url=settings.TMS_BASE_URL, api_key=settings.TMS_API_KEY)
        try:
            page = await client.list_ndrs(status="open", page=1, per_page=25)
            items = page.get("data") or []
            for item in items:
                await upsert_ndr_event(tenant_hash, item)
            logger.info("Startup hydrated %d open NDRs for Ops Console", len(items))
        finally:
            await client.aclose()
    except Exception as exc:
        logger.warning("Startup NDR hydration skipped: %s", exc)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    install_log_filter()
    await init_db()
    await seed_brand_configs()
    await _reconcile_on_startup()
    await _hydrate_initial_ndrs()
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Dellivery NDR Rescue", version="1.0.0", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    async def health() -> dict[str, object]:
        s = get_settings()
        return {
            "status": "ok",
            "db_backend": s.db_backend(),
            "llm_provider": s.LLM_PROVIDER,
            "eval_hooks_enabled": s.ENABLE_EVAL_HOOKS,
        }

    if settings.ENABLE_EVAL_HOOKS:
        app.include_router(eval_router)
    app.include_router(ops_router)
    app.include_router(chat_router)
    app.include_router(voice_router)

    dist_dir = settings.project_root() / "frontend" / "dist"
    if dist_dir.exists() and (dist_dir / "index.html").exists():
        assets_dir = dist_dir / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        async def serve_spa(full_path: str) -> FileResponse:
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            candidate = (dist_dir / full_path).resolve()
            if full_path and candidate.is_file() and dist_dir.resolve() in candidate.parents:
                return FileResponse(str(candidate))
            return FileResponse(str(dist_dir / "index.html"))

    return app


app = create_app()
