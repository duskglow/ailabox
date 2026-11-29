"""FastAPI application factory."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from ailabox import __version__
from ailabox.ai import runtime as ai_runtime
from ailabox.api.v1 import router as v1_router
from ailabox.auth.ratelimit import LoginThrottle
from ailabox.config import Settings, get_settings
from ailabox.db import engine as db_engine
from ailabox.db.migrate import upgrade
from ailabox.events import EventBroker
from ailabox.keys import load_secret_key
from ailabox.setup_state import issue_setup_token
from ailabox.stalwart import close_shared_clients

log = logging.getLogger("ailabox")


async def _startup(settings: Settings) -> None:
    if settings.database.auto_migrate:
        # Alembic's env runs its own event loop, so run it on a worker thread.
        await asyncio.to_thread(upgrade, settings.database.url.get_secret_value())
    db_engine.init_engine(settings)
    async with db_engine.session_factory()() as db:
        await load_secret_key(db, settings)
        token = await issue_setup_token(db, settings)
    # AI settings saved in the app win over the configuration file's.
    await ai_runtime.apply(settings, db_engine.session_factory())
    if token:
        log.warning(
            "Ailabox needs setup. Open %s and enter this setup token: %s",
            settings.server.public_url,
            token,
        )


async def _unload_idle_translators() -> None:
    """Free the memory of built-in translation packs nobody has used for a while."""
    from ailabox.translate import builtin

    while True:
        await asyncio.sleep(60)
        builtin.sweep()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        ai_runtime.file_settings(settings)  # before anything saved can replace it
        await _startup(settings)
        app.state.events.start()
        watcher = ai_runtime.start_watching(settings, db_engine.session_factory())
        sweeper = asyncio.create_task(_unload_idle_translators())
        try:
            yield
        finally:
            sweeper.cancel()
            await ai_runtime.stop_watching(watcher)
            await app.state.events.stop()
            await close_shared_clients()
            await db_engine.dispose_engine()

    app = FastAPI(
        title="Ailabox API",
        version=__version__,
        description=(
            "REST API for Ailabox. Browser clients authenticate with a session cookie and "
            "send the `X-CSRF-Token` header on unsafe requests; scripts use "
            "`Authorization: Bearer <api token>`."
        ),
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.dependency_overrides[get_settings] = lambda: settings
    app.state.login_throttle = LoginThrottle(
        settings.security.login_max_failures, settings.security.login_lockout_seconds
    )
    app.state.events = EventBroker(settings.database.url.get_secret_value())
    app.include_router(v1_router)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        response: Response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if request.url.path.startswith("/api/") and not request.url.path.startswith("/api/docs"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(asyncio.TimeoutError)
    async def _timeout(_: Request, __: Exception) -> JSONResponse:
        return JSONResponse({"detail": "Upstream timed out."}, status_code=504)

    return app
