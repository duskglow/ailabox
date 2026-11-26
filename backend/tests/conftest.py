"""Test fixtures.

Unit tests need nothing. Tests marked ``db`` need PostgreSQL: set
``NEUTRON_TEST_DATABASE_URL`` to a database the tests may wipe, e.g.
``postgresql+asyncpg://neutron:neutron@localhost:5432/neutron_test``.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

TEST_DB_URL = os.environ.get("NEUTRON_TEST_DATABASE_URL", "")
if TEST_DB_URL.startswith(("postgres://", "postgresql://")):
    TEST_DB_URL = "postgresql+asyncpg://" + TEST_DB_URL.split("://", 1)[1]


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if TEST_DB_URL:
        return
    skip = pytest.mark.skip(reason="NEUTRON_TEST_DATABASE_URL not set")
    for item in items:
        if "db" in item.keywords:
            item.add_marker(skip)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "db: needs a PostgreSQL test database")


@pytest.fixture
async def app_client() -> AsyncIterator[AsyncClient]:
    """An API client against a freshly reset database."""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from neutron.app import create_app
    from neutron.config import Settings

    # Drop only what the test role owns. Extensions such as `vector` were created by a
    # superuser and must survive, because the test role can't create them again.
    engine = create_async_engine(TEST_DB_URL)
    async with engine.begin() as conn:
        await conn.execute(text("DROP OWNED BY CURRENT_USER CASCADE"))
    await engine.dispose()

    settings = Settings(
        database={"url": TEST_DB_URL, "pool_size": 2},  # type: ignore[arg-type]
        security={"setup_token": "test-setup-token"},  # type: ignore[arg-type]
        server={"public_url": "http://testserver"},  # type: ignore[arg-type]
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client
