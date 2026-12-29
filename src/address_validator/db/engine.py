"""PostgreSQL async engine — lifecycle and Alembic migrations.

Environment variables
---------------------
VALIDATION_CACHE_DSN
    PostgreSQL connection string in SQLAlchemy async format.
    Example: postgresql+asyncpg://user:pass@localhost/address_validator
    When set, ``init_engine()`` creates the shared engine and runs Alembic
    migrations at startup.  When unset, init is a no-op (parse/standardize
    endpoints work without a database).
"""

import asyncio
import logging
import os
from urllib.parse import urlparse, urlunparse

from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from address_validator.db.schema_state import SchemaState, compare
from alembic import command

logger = logging.getLogger(__name__)

# Module-level singleton — shared across all requests.
_engine: AsyncEngine | None = None


async def init_engine() -> None:
    """Create the shared async engine and run Alembic migrations.

    Must be called exactly once during application startup (from the FastAPI
    lifespan hook) before any request handling begins.  Raises when the
    database is unreachable or its schema revision can't be placed.  One that is
    ahead of this code is left as it is: the build before a migration has to
    start after it, or a deploy could neither switch back nor roll back (#485).
    """
    global _engine  # noqa: PLW0603
    if _engine is not None:
        return
    dsn = os.environ.get("VALIDATION_CACHE_DSN", "").strip()
    if not dsn:
        logger.debug("engine: VALIDATION_CACHE_DSN not set — skipping engine init")
        return
    logger.debug("engine: creating engine dsn=%s", _redact_dsn(dsn))
    # pool_pre_ping: a Postgres restart closes the pooled connections, and the
    # pool would hand one out untested: a 503 from /api/v2/health, or a cache
    # lookup or audit write that fails open. Costs ~0.3 ms per checkout (#536).
    _engine = create_async_engine(dsn, pool_size=5, max_overflow=10, pool_pre_ping=True)
    try:
        schema = await compare(_engine)
        if schema.state is SchemaState.AHEAD:
            logger.warning(
                "engine: database schema %s is ahead of this build's %s; not migrating",
                schema.database,
                schema.head,
            )
        else:
            await _run_migrations(dsn)
    except Exception:
        await _engine.dispose()
        _engine = None
        raise


def get_engine() -> AsyncEngine:
    """Return the shared async engine.

    Raises ``RuntimeError`` if :func:`init_engine` has not been called.
    """
    if _engine is None:
        raise RuntimeError("Engine not initialised — call init_engine() during startup")
    return _engine


async def close_engine() -> None:
    """Dispose the shared engine. Called from the FastAPI lifespan shutdown hook."""
    global _engine  # noqa: PLW0603
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        logger.debug("engine: engine disposed")


async def _run_migrations(dsn: str) -> None:
    """Run ``alembic upgrade head`` programmatically against *dsn*."""
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", dsn)

    # Tell alembic/env.py to skip its fileConfig() call — alembic.ini's
    # [logger_root] sets level=WARNING and would clobber the root level set by
    # core.logging.configure_logging() (LOG_LEVEL, default INFO), silently
    # dropping every INFO log from address_validator.* for the rest of the
    # process lifetime. See #124; the logging seam itself is #185.
    # Save/restore any prior value so an external export of the same var
    # (e.g. from the launching shell) survives this call unchanged.
    skip_var = "ALEMBIC_SKIP_LOGGING_CONFIG"
    prior = os.environ.get(skip_var)
    os.environ[skip_var] = "1"
    try:
        logger.debug("engine: running alembic upgrade head")
        await asyncio.get_running_loop().run_in_executor(None, lambda: command.upgrade(cfg, "head"))
        logger.debug("engine: schema up to date")
    finally:
        if prior is None:
            os.environ.pop(skip_var, None)
        else:
            os.environ[skip_var] = prior


def _redact_dsn(dsn: str) -> str:
    """Return the DSN with the password replaced by '***'."""
    try:
        parsed = urlparse(dsn)
        if parsed.password:
            netloc = parsed.hostname or ""
            if parsed.username:
                netloc = f"{parsed.username}:***@{netloc}"
            if parsed.port:
                netloc = f"{netloc}:{parsed.port}"
            redacted = parsed._replace(netloc=netloc)
            return urlunparse(redacted)
    except Exception:  # noqa: S110
        pass
    return dsn
