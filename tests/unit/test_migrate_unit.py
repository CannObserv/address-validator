"""The migration unit's sandbox lets asyncpg connect (#485).

asyncpg looks for ``~/.postgresql/postgresql.key`` before it connects. Under
``ProtectHome=yes`` that lookup raises PermissionError, where a missing file is
simply skipped, so the first production deploy stopped at its migration. An
empty home (``tmpfs``) hides as much, and the lookup finds nothing.
"""

from __future__ import annotations

from pathlib import Path

UNIT = Path(__file__).parents[2] / "deploy" / "address-validator-migrate@.service"


def test_home_is_hidden_but_searchable():
    lines = UNIT.read_text(encoding="utf-8").splitlines()
    assert [line for line in lines if line.startswith("ProtectHome=")] == ["ProtectHome=tmpfs"]
