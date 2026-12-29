"""``.skills/deploy_command`` names the release deploy and stays committed (#485).

shipping-work's ``run-deploy-command.sh`` reads it from the primary checkout.
**Absent, it exits 3** and the ship falls back to offering a migration and a
``systemctl restart``: the restart would run the old release and read as a
deploy, and the migration would skip the deploy's checks. Nothing errors, so this
test is the notice.

The vendored reader runs here with ``--check``, which runs no deploy, on a scratch
repository holding this tree's knobs. It ships in a submodule CI doesn't
initialise: off this host that is a skip, on it a failure.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
KNOB_REL = ".skills/deploy_command"
READER = REPO_ROOT / "skills" / "shipping-work" / "scripts" / "run-deploy-command.sh"
HOST = "address-validator"

# git exports GIT_DIR to every hook it runs, and it beats ``-C``.
GIT_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
        env=GIT_ENV,
    )
    return done.stdout.strip()


def test_the_knob_waits_for_the_release_deploy() -> None:
    """``setsid`` alone returns 0 once the deploy has started, not once it worked."""
    lines = (REPO_ROOT / KNOB_REL).read_text().splitlines()
    commands = [ln.split() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    assert commands == [["setsid", "-w", "scripts/deploy.sh"]]
    assert os.access(REPO_ROOT / "scripts" / "deploy.sh", os.X_OK)


def test_the_knob_is_committed() -> None:
    if not (REPO_ROOT / ".git").exists():
        pytest.skip("not a git checkout (a source export): nothing to be tracked in")
    assert _git(REPO_ROOT, "ls-files", KNOB_REL) == KNOB_REL


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A main checkout with these knobs, level with its origin."""
    if not READER.is_file():
        if socket.gethostname() == HOST:
            pytest.fail(f"{READER} missing on the host: run bash .skills/doctor.sh")
        pytest.skip("skills submodule not initialised")
    if shutil.which("setsid") is None:
        pytest.skip("no setsid")
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(tmp_path, "init", "-q", "-b", "main", str(work))
    (work / ".skills").mkdir()
    for name in ("deploy_command", "merge_mode"):
        shutil.copy(REPO_ROOT / ".skills" / name, work / ".skills" / name)
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "knobs")
    _git(work, "remote", "add", "origin", str(origin))
    _git(work, "push", "-qu", "origin", "main")
    return work


def _check(work: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(READER), "--check"],
        cwd=work,
        capture_output=True,
        text=True,
        check=False,
        env=GIT_ENV,
    )


def test_a_ship_on_main_would_deploy_the_pushed_commit(checkout: Path) -> None:
    done = _check(checkout)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == [
        "setsid",
        "-w",
        "scripts/deploy.sh",
        _git(checkout, "rev-parse", "HEAD"),
    ]


def test_a_ship_on_a_branch_deploys_nothing(checkout: Path) -> None:
    _git(checkout, "switch", "-qc", "feature")
    _git(checkout, "push", "-qu", "origin", "feature")
    done = _check(checkout)
    assert done.returncode == 2
    assert "HEAD is on feature" in done.stderr
