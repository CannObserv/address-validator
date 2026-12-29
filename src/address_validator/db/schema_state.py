"""Where the database's schema stands against this code's migrations (#485).

Alembic can't upgrade a database whose revision it doesn't know, so without
this check a build from before a migration could not start after it: neither a
deploy's switch back nor a rollback would come up. Migrations are expand-only
(docs/SENSITIVE-AREAS.md), so an older build runs on a newer schema.

"Ahead" is read from the number: this repo's revisions are ``001``, ``002``, …
Any other unknown revision is an error, because it means another database.

As a command, for the deploy's migrate unit::

    python -m address_validator.db.schema_state

exits 0 when there is nothing to do (current or ahead), 3 when the database is
behind or empty, and 1 for anything else, an unset ``VALIDATION_CACHE_DSN``
included: ``alembic.ini``'s default is never used. Run it from the root of a
checkout or release, where ``alembic.ini`` is.
"""

import asyncio
import os
import re
import sys
from collections.abc import Collection
from enum import Enum
from typing import NamedTuple

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

_NUMBERED = re.compile(r"[0-9]+")


class SchemaState(Enum):
    BEHIND = "behind"  # or empty
    CURRENT = "current"
    AHEAD = "ahead"


EXIT_CODES = {SchemaState.CURRENT: 0, SchemaState.AHEAD: 0, SchemaState.BEHIND: 3}


class SchemaStateError(RuntimeError):
    """The database's revision can't be placed against this code's migrations."""


class Comparison(NamedTuple):
    state: SchemaState
    database: str | None  # None: never migrated
    head: str


def _scripts() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config("alembic.ini"))


def code_head() -> str:
    """The newest migration in this code. Raises when there isn't exactly one."""
    heads = _scripts().get_heads()
    if len(heads) != 1:
        raise SchemaStateError(f"expected one Alembic head, found {len(heads)}: {sorted(heads)}")
    return heads[0]


def classify(revisions: Collection[str], *, head: str, known: Collection[str]) -> SchemaState:
    """Place the database's *revisions* (its ``alembic_version`` rows) against the code's."""
    if not revisions:
        return SchemaState.BEHIND
    if len(revisions) > 1:
        raise SchemaStateError(f"the database has {len(revisions)} revisions: {sorted(revisions)}")
    (revision,) = revisions
    if revision == head:
        return SchemaState.CURRENT
    if revision in known:
        return SchemaState.BEHIND
    if _NUMBERED.fullmatch(revision) and int(revision) > int(head):
        return SchemaState.AHEAD
    raise SchemaStateError(
        f"the database is at {revision!r}, which is not one of this code's migrations "
        f"(head {head}) nor a later one: is this the right database?"
    )


def _read_revisions(connection: Connection) -> tuple[str, ...]:
    return MigrationContext.configure(connection).get_current_heads()


async def compare(engine: AsyncEngine) -> Comparison:
    """Read the database's revision and place it against this code's migrations."""
    async with engine.connect() as conn:
        revisions = await conn.run_sync(_read_revisions)
    head = code_head()
    known = {script.revision for script in _scripts().walk_revisions()}
    state = classify(revisions, head=head, known=known)
    return Comparison(state, revisions[0] if revisions else None, head)


async def _compare_dsn(dsn: str) -> Comparison:
    engine = create_async_engine(dsn, poolclass=NullPool)
    try:
        return await compare(engine)
    finally:
        await engine.dispose()


def main() -> int:
    dsn = os.environ.get("VALIDATION_CACHE_DSN", "").strip()
    if not dsn:
        print("schema_state: VALIDATION_CACHE_DSN is not set", file=sys.stderr)
        return 1
    try:
        found = asyncio.run(_compare_dsn(dsn))
    except SchemaStateError as exc:
        print(f"schema_state: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        # The class alone: a driver's message can quote the DSN.
        print(f"schema_state: cannot read the database ({type(exc).__name__})", file=sys.stderr)
        return 1
    database = found.database or "empty"
    print(f"schema_state: {found.state.value} (database {database}, code {found.head})")
    return EXIT_CODES[found.state]


if __name__ == "__main__":
    sys.exit(main())
