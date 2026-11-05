from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import router
from app.core.browser_lifecycle import router as browser_router
from app.core.browser_lifecycle import tabs
from app.core.config import settings
from app.core.workers import WorkLane, run_worker, shutdown_workers
from app.engines.registry import engines
from app.models.auth import UserSession
from app.services import statistics_service, storage_service
from app.services import system_state as state
from app.services.demo_data import ensure_demo_dataset
from app.services.jobs import stop_jobs
from app.services.system_state import add_log
from app.services.user_store import initialize_users, restore_user_session


async def maintain_runtime():
    """Evaluate schedules without blocking the API or running HALCON."""
    while True:
        for name, callback in (
            ("storage", storage_service.tick),
            ("statistics", statistics_service.tick),
        ):
            try:
                await run_worker(WorkLane.MAINTENANCE, callback)
            except Exception as error:
                message = f"Scheduled {name}: {error}"
                try:
                    add_log("warning", message)
                except OSError:
                    logging.getLogger(__name__).warning(message)
        await asyncio.sleep(15)


@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_users()
    # Kiosk exit requires signing in during this launch, not yesterday's admin
    # session restored from disk. Browser/server deployments retain restoration.
    restored_session = (
        UserSession()
        if os.environ.get("LENS_DESKTOP_MANAGED") == "1"
        else restore_user_session(state.SESSION)
    )
    if restored_session != state.SESSION:
        state.SESSION = restored_session
        state.save_model("session.json", state.SESSION)
    if settings.auto_create_demo:
        try:
            ensure_demo_dataset()
        except Exception as exc:
            print("Demo dataset creation failed", exc)
    add_log("info", "Backend v3 started")
    await asyncio.to_thread(storage_service.start_recording_worker)
    maintenance = asyncio.create_task(maintain_runtime())
    try:
        yield
    finally:
        await tabs.close()
        maintenance.cancel()
        with suppress(asyncio.CancelledError):
            await maintenance
        await stop_jobs()
        await asyncio.to_thread(engines.close)
        await asyncio.to_thread(storage_service.shutdown_recording)
        await asyncio.to_thread(shutdown_workers)


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description="Emage Group - DMS BV 4Cam Inspection System",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router)
app.include_router(browser_router)


@app.get("/")
def root():
    return {
        "service": settings.app_name,
        "version": "1.0.0",
        "docs": "/docs",
        "health": "/api/v1/health",
    }
