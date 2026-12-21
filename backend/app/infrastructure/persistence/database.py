"""Async engine and session factory.

The engine owns the connection pool. There is one per process, created at
startup and disposed at shutdown (see app.main lifespan). Creating an engine
does not connect; the first query does.
"""

import asyncio

from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings


def create_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(
        settings.database_url.get_secret_value(),
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
        # Validates a pooled connection before use, so a database restart
        # doesn't surface as errors on the first requests afterwards.
        pool_pre_ping=True,
        connect_args={"timeout": settings.db_connect_timeout_seconds},
    )


def listen_dsn(settings: Settings) -> str:
    """The database URL as plain asyncpg expects it (no SQLAlchemy driver suffix)."""
    url = make_url(settings.database_url.get_secret_value()).set(drivername="postgresql")
    return url.render_as_string(hide_password=False)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False: objects stay readable after commit. With async
    # sessions, an expired attribute would trigger implicit I/O on access,
    # which raises instead of silently blocking.
    return async_sessionmaker(engine, expire_on_commit=False)


async def ping(engine: AsyncEngine, timeout_seconds: float) -> None:
    """Raise if the database can't answer `SELECT 1` within the timeout."""
    async with asyncio.timeout(timeout_seconds), engine.connect() as connection:
        await connection.execute(text("SELECT 1"))
