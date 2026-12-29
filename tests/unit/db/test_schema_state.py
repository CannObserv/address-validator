"""The database's revision against the code's: ``db.schema_state`` (#485).

A release that migrates can be switched back or rolled back, so an older build
has to start on a database that is ahead of it. The real cases run against the
standing ``<test db>_rehearsal`` database (docs/RECOVERY.md), emptied around
each test: the shared test database is never put ahead.
"""

import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from address_validator.db import schema_state
from address_validator.db.engine import close_engine, get_engine, init_engine
from address_validator.db.schema_state import (
    SchemaState,
    SchemaStateError,
    classify,
    code_head,
    compare,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


async def _execute(dsn: str, *statements: str) -> None:
    engine = create_async_engine(dsn, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            for statement in statements:
                await conn.execute(text(statement))
    finally:
        await engine.dispose()


@pytest.fixture
async def scratch_dsn(monkeypatch: pytest.MonkeyPatch):
    """``<test db>_rehearsal``, emptied, as the app's own database."""
    dsn = os.environ["VALIDATION_CACHE_DSN"] + "_rehearsal"
    assert "address_validator_test" in dsn
    empty = ("DROP SCHEMA IF EXISTS public CASCADE", "CREATE SCHEMA public")
    await close_engine()
    await _execute(dsn, *empty)
    monkeypatch.setenv("VALIDATION_CACHE_DSN", dsn)
    yield dsn
    await close_engine()
    await _execute(dsn, *empty)


async def _migrate() -> None:
    await init_engine()
    await close_engine()


def _next_revision() -> str:
    return f"{int(code_head()) + 1:03d}"


def _run_cli(**env: str) -> subprocess.CompletedProcess[str]:
    base = {k: v for k, v in os.environ.items() if k != "VALIDATION_CACHE_DSN"}
    return subprocess.run(
        [sys.executable, "-m", "address_validator.db.schema_state"],
        cwd=REPO_ROOT,
        env={**base, "PYTHONPATH": "src", **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


class TestClassify:
    KNOWN = frozenset({"001", "002", "003"})

    @pytest.mark.parametrize(
        ("revisions", "state"),
        [
            ((), SchemaState.BEHIND),
            (("002",), SchemaState.BEHIND),
            (("003",), SchemaState.CURRENT),
            (("004",), SchemaState.AHEAD),
            (("1000",), SchemaState.AHEAD),
        ],
    )
    def test_states(self, revisions: tuple[str, ...], state: SchemaState) -> None:
        assert classify(revisions, head="003", known=self.KNOWN) is state

    @pytest.mark.parametrize("revision", ["000", "a1b2c3d4e5f6", "4x", "", "-4", "٤"])
    def test_an_unknown_revision_that_is_not_a_later_number_is_an_error(
        self, revision: str
    ) -> None:
        """Another app's database, not a later release of this one."""
        with pytest.raises(SchemaStateError, match="not one of this code's"):
            classify((revision,), head="003", known=self.KNOWN)

    def test_more_than_one_revision_is_an_error(self) -> None:
        with pytest.raises(SchemaStateError, match="2 revisions"):
            classify(("002", "003"), head="003", known=self.KNOWN)


def test_every_migration_is_a_number_no_later_than_the_head() -> None:
    """ "Ahead" is read from the number, so a hash revision would break it."""
    head = code_head()
    for path in (REPO_ROOT / "alembic" / "versions").glob("*.py"):
        number = path.name.split("_", 1)[0]
        assert number.isdecimal(), path.name
        assert int(number) <= int(head), path.name


class TestStartup:
    async def test_starts_on_a_database_that_is_ahead(
        self, scratch_dsn: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        await _migrate()
        ahead = _next_revision()
        await _execute(scratch_dsn, f"UPDATE alembic_version SET version_num = '{ahead}'")

        with caplog.at_level(logging.WARNING, logger="address_validator.db.engine"):
            await init_engine()

        async with get_engine().connect() as conn:
            found = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar()
        assert found == ahead  # left as it was
        (record,) = [r for r in caplog.records if r.name == "address_validator.db.engine"]
        assert record.levelno == logging.WARNING
        assert ahead in record.getMessage()
        assert code_head() in record.getMessage()

    async def test_still_fails_on_a_revision_it_cannot_place(self, scratch_dsn: str) -> None:
        await _migrate()
        await _execute(scratch_dsn, "UPDATE alembic_version SET version_num = 'a1b2c3d4'")
        with pytest.raises(SchemaStateError):
            await init_engine()
        with pytest.raises(RuntimeError, match="init_engine"):
            get_engine()

    async def test_still_migrates_an_empty_database(self, scratch_dsn: str) -> None:
        await init_engine()
        assert (await compare(get_engine())).state is SchemaState.CURRENT


class TestCommand:
    """The exit codes ``address-validator-migrate@.service`` branches on."""

    async def test_exit_codes_against_a_database(self, scratch_dsn: str) -> None:
        empty = _run_cli(VALIDATION_CACHE_DSN=scratch_dsn)
        assert empty.returncode == 3, empty.stderr

        await _migrate()
        current = _run_cli(VALIDATION_CACHE_DSN=scratch_dsn)
        assert current.returncode == 0, current.stderr

        await _execute(scratch_dsn, "UPDATE alembic_version SET version_num = '021'")
        behind = _run_cli(VALIDATION_CACHE_DSN=scratch_dsn)
        assert behind.returncode == 3, behind.stderr

        await _execute(
            scratch_dsn, f"UPDATE alembic_version SET version_num = '{_next_revision()}'"
        )
        ahead = _run_cli(VALIDATION_CACHE_DSN=scratch_dsn)
        assert ahead.returncode == 0, ahead.stderr
        assert "ahead" in ahead.stdout

        await _execute(scratch_dsn, "UPDATE alembic_version SET version_num = 'a1b2c3d4'")
        assert _run_cli(VALIDATION_CACHE_DSN=scratch_dsn).returncode == 1

    def test_no_dsn_is_an_error(self) -> None:
        """Never alembic.ini's default, which names the production database."""
        run = _run_cli()
        assert run.returncode == 1
        assert "VALIDATION_CACHE_DSN" in run.stderr

    def test_an_unreachable_database_is_an_error_without_its_password(self) -> None:
        run = _run_cli(VALIDATION_CACHE_DSN="postgresql+asyncpg://u:hunter2@127.0.0.1:1/nope")
        assert run.returncode == 1
        assert "hunter2" not in run.stdout + run.stderr
        assert "Traceback" not in run.stderr


def test_exit_code_for_every_state() -> None:
    assert set(schema_state.EXIT_CODES) == set(SchemaState)
