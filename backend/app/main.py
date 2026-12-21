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
from app.core.db import init_db
from app.core.logging_filter import install_log_filter
from app.tms.client import TMSClient
from app.tms.ledger import WriteLedgerCoordinator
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


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    install_log_filter()
    await init_db()
    await seed_brand_configs()
    await _reconcile_on_startup()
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
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    if settings.ENABLE_EVAL_HOOKS:
        app.include_router(eval_router)
    app.include_router(ops_router)
    app.include_router(chat_router)
    app.include_router(voice_router)

    dist_dir: Path = settings.project_root() / "frontend" / "dist"
    if dist_dir.exists() and (dist_dir / "index.html").exists():
        assets_dir = dist_dir / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        async def serve_spa(full_path: str):
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not found")
            candidate = (dist_dir / full_path).resolve()
            if full_path and candidate.is_file() and str(candidate).startswith(str(dist_dir.resolve())):
                return FileResponse(str(candidate))
            return FileResponse(str(dist_dir / "index.html"))

    return app


app = create_app()
