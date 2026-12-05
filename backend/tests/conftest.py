"""Test fixtures.

Unit tests need nothing. Tests marked ``db`` need PostgreSQL: set
``AILABOX_TEST_DATABASE_URL`` to a database the tests may wipe, e.g.
``postgresql+asyncpg://ailabox:ailabox@localhost:5432/ailabox_test``.

Tests marked ``stalwart`` also need a Stalwart server of their own:
``AILABOX_TEST_STALWART_URL``, ``AILABOX_TEST_STALWART_USER`` and
``AILABOX_TEST_STALWART_PASSWORD`` (and ``AILABOX_TEST_IMAP_PORT`` if its IMAP isn't on
993). Never point them at a server with real mail: the tests create and delete
accounts and domains and change how outgoing mail is routed. A throwaway container is
enough, e.g. ``stalwartlabs/stalwart`` with ``{"@type": "RocksDb", "path":
"/var/lib/stalwart/"}`` as its config.json and ``STALWART_RECOVERY_ADMIN`` set.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

TEST_DB_URL = os.environ.get("AILABOX_TEST_DATABASE_URL", "")
if TEST_DB_URL.startswith(("postgres://", "postgresql://")):
    TEST_DB_URL = "postgresql+asyncpg://" + TEST_DB_URL.split("://", 1)[1]

STALWART = {
    "url": os.environ.get("AILABOX_TEST_STALWART_URL", ""),
    "user": os.environ.get("AILABOX_TEST_STALWART_USER", ""),
    "password": os.environ.get("AILABOX_TEST_STALWART_PASSWORD", ""),
}


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    skip_db = pytest.mark.skip(reason="AILABOX_TEST_DATABASE_URL not set")
    skip_stalwart = pytest.mark.skip(reason="AILABOX_TEST_STALWART_* not set")
    for item in items:
        if "db" in item.keywords and not TEST_DB_URL:
            item.add_marker(skip_db)
        elif "stalwart" in item.keywords and not all(STALWART.values()):
            item.add_marker(skip_stalwart)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "db: needs a PostgreSQL test database")
    config.addinivalue_line("markers", "stalwart: needs a Stalwart test server")


@pytest.fixture(autouse=True)
def _fresh_policies() -> None:
    """Policies are cached per process for a few seconds; each test starts without."""
    from ailabox import policy

    policy.forget()


@pytest.fixture
async def app_client() -> AsyncIterator[AsyncClient]:
    """An API client against a freshly reset database."""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from ailabox.app import create_app
    from ailabox.config import Settings

    # Drop only what the test role owns. Extensions such as `vector` were created by a
    # superuser and must survive, because the test role can't create them again.
    engine = create_async_engine(TEST_DB_URL)
    async with engine.begin() as conn:
        await conn.execute(text("DROP OWNED BY CURRENT_USER CASCADE"))
    await engine.dispose()

    stalwart = (
        {
            "url": STALWART["url"],
            "admin_user": STALWART["user"],
            "admin_password": STALWART["password"],
        }
        if all(STALWART.values())
        else {}
    )
    settings = Settings(
        database={"url": TEST_DB_URL, "pool_size": 4},  # type: ignore[arg-type]
        security={"setup_token": "test-setup-token"},  # type: ignore[arg-type]
        server={"public_url": "http://testserver"},  # type: ignore[arg-type]
        stalwart=stalwart,  # type: ignore[arg-type]
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client
