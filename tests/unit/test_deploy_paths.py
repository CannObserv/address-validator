"""Every repo path that a file in ``deploy/`` names exists (#485).

The host configs carry their own install command in a comment. When they moved
from ``infra/`` to ``deploy/``, eight of them went on naming files that were
gone, and nothing noticed. A path of another repo needs that repo's name
in front, as in ``CannObserv/provisioner docs/BACKUP.md``.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

#: A path from the repo root, not the tail of a longer one (``/etc/x/deploy/y``).
NAMED = re.compile(
    r"(?<![\w./-])((?:alembic|deploy|docs|infra|scripts|src|tests)/"
    r"(?:[\w@.*/-]|\{[\w,.-]+\})*(?:[\w*]|\{[\w,.-]+\}))"
)
ELSEWHERE = re.compile(r"\b(?:CannObserv|gregoryfoster)/[\w-]+(?:'s)? $")


def _named(text: str) -> list[str]:
    """The repo paths in *text*, without another repo's."""
    return [m[1] for m in NAMED.finditer(text) if not ELSEWHERE.search(text[: m.start()])]


def _exists(path: str) -> bool:
    """``a.{b,c}`` needs both ``a.b`` and ``a.c``; ``*`` needs one match."""
    if braces := re.search(r"\{([^}]+)\}", path):
        return all(_exists(path.replace(braces[0], one, 1)) for one in braces[1].split(","))
    return any(REPO.glob(path)) if "*" in path else (REPO / path).exists()


def _tracked() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "deploy"], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout.split()
    return [REPO / name for name in out if not name.endswith(".asc")]


def test_the_reader_finds_a_path_and_skips_another_repos():
    text = (
        "# sudo cp infra/a.conf /etc/x/deploy/b.conf && see docs/HOST-MEMORY.md.\n"
        "# CannObserv/provisioner docs/BACKUP.md; python infra/backup_db.py\n"
    )
    assert _named(text) == ["infra/a.conf", "docs/HOST-MEMORY.md", "infra/backup_db.py"]


def test_a_brace_pattern_needs_every_file_it_names():
    good = "deploy/address-validator-backup.{service,timer}"
    assert _named(f"# {good}, and more") == [good]
    assert _exists(good)
    assert not _exists("deploy/address-validator-backup.{service,gone}")
    assert _exists("deploy/address-validator-*.timer")


def test_deploy_names_paths_at_all():
    assert any(_named(path.read_text(encoding="utf-8")) for path in _tracked())


@pytest.mark.parametrize("path", _tracked(), ids=lambda p: str(p.relative_to(REPO / "deploy")))
def test_the_paths_it_names_exist(path: Path):
    gone = [name for name in _named(path.read_text(encoding="utf-8")) if not _exists(name)]
    assert not gone, f"{path.relative_to(REPO)} names {gone}, which this repo doesn't have"
