"""Drift test for the `.skills/worktree_venv` opt-out (GH #201).

On the service box the main checkout's ``.venv`` runs the operator's scripts:
the restore, the patch run's helpers, and the units themselves if a move back
from the releases is ever needed (#485). The ``link`` default of
``worktree-create.sh`` would hand every worktree a symlink to it, and a
``uv sync`` in such a worktree *prunes* packages out from under them.

The opt-out is a single untracked, gitignored file. Nothing else notices if it
goes missing (a VM rebuild, an over-eager clean). This test is the notice.

It is deliberately machine-scoped, by hostname: every other clone and CI gets
the `link` default, which is correct there, and skips. Until #485 it read the
unit's ``WorkingDirectory=``, which is now a release, not a checkout.
"""

from __future__ import annotations

import socket
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
HOST = "address-validator"


def _primary_checkout() -> Path | None:
    """The main checkout, even when this runs from a linked worktree.

    ``--git-common-dir`` points at the primary ``.git`` from anywhere in the
    worktree set, but it returns a path relative to the process's *own* cwd —
    ``../../.git`` from ``tests/unit`` in the main checkout, an absolute path
    from a worktree. Joining it onto the directory we handed the subprocess is
    correct for both; ``Path(out).resolve()`` is correct only for the absolute
    case and silently produced ``/home`` for the other one.

    Returns None when there is no git to ask — a source export or a container
    without git is "some other environment", which is a skip, not an error.
    """
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            check=True,
            cwd=HERE,
        ).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return None
    return (HERE / out).resolve().parent


def test_worktree_venv_is_none_on_the_service_box() -> None:
    if socket.gethostname() != HOST:
        pytest.skip(f"not {HOST}: the `link` default is correct here")

    primary = _primary_checkout()
    assert primary is not None, "no primary checkout found on the service box"
    # The first version of this test resolved the wrong directory and skipped.
    assert (primary / ".git").is_dir(), f"{primary} is not the primary checkout"

    knob = primary / ".skills" / "worktree_venv"
    assert knob.is_file(), (
        f"missing {knob}\n\n"
        "worktree-create.sh's `link` default would symlink this checkout's venv "
        "into every worktree, where a `uv sync` prunes it out from under the "
        "operator's scripts. Restore it:\n\n"
        "    echo none > .skills/worktree_venv\n\n"
        "See docs/DEPLOYMENT.md -> 'Why `none` and not `link`' (GH #201)."
    )
    actual = knob.read_text(encoding="utf-8").strip()
    assert actual == "none", (
        f"{knob} must read 'none' on the service box, not {actual!r} — "
        "see docs/DEPLOYMENT.md (GH #201)."
    )
