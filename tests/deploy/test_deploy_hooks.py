"""This repo's deploy hooks, run through its installed core (deploying-releases, #640).

``deploy_harness.py`` beside it is the installed harness, never edited here: it
builds a throwaway origin, checkout, deploy root and host from this repo's own
tree, with stubs for systemd, sudo, uv and GitHub, and runs
``scripts/deploy.sh`` there with these hooks. Its docstring lists the ``FAKE_*``
failures.

The harness's release venv is a stub, so ``post_build_check``'s Python runs here
on this checkout and its real venv instead, in the tests at the end.

Linux only, as the core is: elsewhere these skip, loudly, and
``GNUBIN_REQUIRED=1`` makes that a failure.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
HARNESS = HERE / "deploy_harness.py"
HOOKS = REPO / "scripts" / "deploy_hooks.sh"
MARK_SHA = "# deploying-releases-harness-sha256: "

API = "address-validator.service"
MIGRATE = "address-validator-migrate@.service"
HEALTH = "http://127.0.0.1:8000/api/v2/health"
MODEL = "src/address_validator/custom_model/usaddr-custom.crfsuite"
VENDOR = "skills-vendor/gregoryfoster-skills"
SECRET = "nk_not_a_real_key"


def _load():
    """By path, so no package layout under tests/ is assumed."""
    spec = importlib.util.spec_from_file_location("deploy_harness", HARNESS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


deploy_harness = _load()


def _health(h, **changed) -> dict:
    """``/api/v2/health`` as the app answers it, the libpostal state included."""
    body = {"status": "ok", "database": "ok", "libpostal": "ok", "revision": h.BUILD}
    return {**body, **changed}


def _env_file(h, *lines: str) -> None:
    path = h.host / "etc" / "address-validator" / ".env"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{line}\n" for line in (f"API_KEY={SECRET}", *lines)))


def _complete_the_tree(h) -> None:
    """What the harness's copy of the tree leaves out. It takes no submodule, and
    ``build_extra`` reads one: a stand-in at the same path, pinned by the commit."""
    vendor = h.checkout / VENDOR
    for rel in ("skills/patching-hosts/scripts/due.sh", "skills/other/SKILL.md"):
        (vendor / rel).parent.mkdir(parents=True, exist_ok=True)
        (vendor / rel).write_text("stand-in\n")
    git = deploy_harness.git
    git(vendor, "init", "-q")
    h._commit(vendor, "stand-in skills", push=False)
    # Tracked here, past its own .gitignore, which the harness's `add -A` obeys.
    git(h.checkout, "add", "-f", MODEL)
    h.main.append(h._commit(h.checkout, "pin the stand-in skills", push=True))


@pytest.fixture
def harness(tmp_path):
    h = deploy_harness.Harness(REPO, tmp_path)
    _complete_the_tree(h)
    _env_file(h, f"CUSTOM_MODEL_PATH={MODEL}")
    h.health(HEALTH, API, body=_health(h))
    yield h
    h.cleanup()


def _live(h) -> str | None:
    return h.target("live")


def _refused(h, result, *words: str) -> None:
    """Exit 1 with each word said, nothing linked, and no secret printed."""
    said = result.stdout + result.stderr
    assert result.returncode == 1, said
    for word in words:
        assert word in said, said
    assert _live(h) is None
    assert SECRET not in said + h.log.read_text()


def test_the_harness_is_unedited():
    text = HARNESS.read_text()
    match = re.search(rf"^{re.escape(MARK_SHA)}(\w+)$", text, flags=re.M)
    assert match, "deploy_harness.py has no marker: run install.sh --harness"
    zeroed = text.replace(match.group(0), MARK_SHA + "0" * 64, 1)
    assert hashlib.sha256(zeroed.encode()).hexdigest() == match.group(1), (
        "tests/deploy/deploy_harness.py was edited by hand: raise the change on "
        "gregoryfoster/skills, then install.sh --harness"
    )


def test_a_deploy_of_main_verifies(harness):
    result = harness.deploy()
    said = result.stdout + result.stderr
    assert result.returncode == 0, said
    build = harness.build(harness.main[-1])
    assert _live(harness).endswith(f"releases/{build}")
    # The app, never a oneshot: a forced run could delete rows.
    calls = harness.calls()
    assert f"curl {HEALTH}" in calls
    started = [c for c in calls if re.search(r"systemctl start ", c)]
    assert started == [f"sudo systemctl start address-validator-migrate@{build}.service"]
    # The patching skill, at the pin, for the two root units; nothing else of it.
    skills = harness.release(harness.main[-1]) / VENDOR / "skills"
    assert [p.name for p in skills.iterdir()] == ["patching-hosts"]
    assert SECRET not in said


def test_a_service_that_dies_on_the_new_build_switches_back(harness):
    assert harness.deploy().returncode == 0
    before = _live(harness)
    sha = harness.push()
    result = harness.deploy(FAKE_DIES_ON=harness.build(sha))
    assert result.returncode == 1, result.stdout + result.stderr
    assert _live(harness) == before


def test_a_first_deploy_that_fails_puts_the_checkouts_units_back(harness):
    """The cutover, and its way back: the units run the checkout, and the first
    build dies. The old units answer ``dev``, from a checkout with no REVISION
    (``core/revision.py``). Delete it once the cutover is done."""
    old = {}
    for path in harness.unit_dir.iterdir():
        text = path.read_text().replace(f"{harness.root}/live", str(harness.checkout))
        path.write_text(text)
        old[path.name] = text
    result = harness.deploy(FAKE_DIES_ON=harness.build(harness.main[-1]))
    assert result.returncode == 1, result.stdout + result.stderr
    assert _live(harness) is None
    assert {p.name: p.read_text() for p in harness.unit_dir.iterdir()} == old
    assert harness.active(API)


# --- pre_switch_check ----------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "said"),
    [
        (None, "is not set"),
        ("CUSTOM_MODEL_PATH=", "is not set"),
        (f"CUSTOM_MODEL_PATH=/home/exedev/address-validator/{MODEL}", "must be relative"),
        ("CUSTOM_MODEL_PATH=src/address_validator/custom_model/../x.crfsuite", "must be relative"),
        (f"CUSTOM_MODEL_PATH={MODEL.replace('custom.', 'gone.')}", "no such model"),
    ],
    ids=["unset", "empty", "absolute", "dotdot", "missing"],
)
def test_a_model_path_the_release_cannot_load_refuses(harness, line, said):
    _env_file(harness, *([line] if line else []))
    result = harness.deploy()
    _refused(harness, result, said, "nothing")
    if line and line.partition("=")[2]:
        assert line.partition("=")[2] not in result.stdout + result.stderr


def test_the_last_quoted_assignment_is_the_one_read(harness):
    """As systemd reads the file."""
    _env_file(harness, "CUSTOM_MODEL_PATH=/old", f'CUSTOM_MODEL_PATH="{MODEL}" ')
    result = harness.deploy()
    assert result.returncode == 0, result.stdout + result.stderr


def test_an_unreadable_env_file_refuses(harness):
    (harness.host / "etc" / "address-validator" / ".env").unlink()
    _refused(harness, harness.deploy(), "cannot read")


# --- migrate -------------------------------------------------------------------


def test_a_failing_migration_refuses(harness):
    assert harness.deploy().returncode == 0
    before = _live(harness)
    harness.push()
    result = harness.deploy(FAKE_START_FAIL="address-validator-migrate@*")
    assert result.returncode == 1
    assert "journalctl -t address-validator-migrate" in result.stderr
    assert _live(harness) == before


def test_the_migrate_unit_is_installed_before_it_starts(harness):
    """The deploy that brings the unit: the core installs units after ``migrate``."""
    harness.uninstall(MIGRATE)
    result = harness.deploy()
    assert result.returncode == 0, result.stdout + result.stderr
    calls = harness.calls()
    install = next(i for i, c in enumerate(calls) if "sudo install" in c and MIGRATE in c)
    reload = calls.index("sudo systemctl daemon-reload")
    start = next(
        i for i, c in enumerate(calls) if "systemctl start address-validator-migrate@" in c
    )
    assert install < reload < start


# --- verify --------------------------------------------------------------------


@pytest.mark.parametrize(
    "changed",
    [{"database": "error"}, {"status": "degraded"}, {"revision": "dev"}, None],
    ids=["database", "status", "stale", "down"],
)
def test_an_unhealthy_api_switches_back(harness, changed):
    assert harness.deploy().returncode == 0
    before = _live(harness)
    build = harness.build(harness.push())
    body = None if changed is None else _health(harness, **changed)
    harness.health_on(build, HEALTH, body)
    result = harness.deploy()
    assert result.returncode == 1, result.stdout + result.stderr
    assert _live(harness) == before


def test_a_libpostal_outage_does_not_fail_a_deploy(harness):
    """As in the health route: the sidecar never decides whether the API is up."""
    build = harness.build(harness.main[-1])
    harness.health_on(build, HEALTH, _health(harness, libpostal="unavailable"))
    assert harness.deploy().returncode == 0


def test_a_fall_back_to_the_bundled_model_fails_the_deploy(harness):
    """Health can't see it: ``core/pipeline_version.py`` logs one WARNING."""
    harness.journal(API, "CUSTOM_MODEL_PATH=x failed to load, using bundled model")
    result = harness.deploy()
    assert result.returncode != 0
    assert "fell back to the bundled model" in result.stderr


def test_an_unread_journal_is_said_not_passed_over(harness):
    said = harness.deploy()
    assert said.returncode == 0, said.stderr
    assert "no journal lines from" in said.stderr
    harness.journal(API, "Application startup complete.")
    harness.push()
    said = harness.deploy()
    assert said.returncode == 0, said.stderr
    assert "no journal lines from" not in said.stderr


def test_the_fallback_message_is_the_apps():
    """The text ``verify`` looks for, in every fallback the app logs."""
    source = (REPO / "src/address_validator/core/pipeline_version.py").read_text()
    warnings = re.findall(r'"(CUSTOM_MODEL_PATH=%s [^"]*)"', source)
    assert len(warnings) == 2
    assert all("using bundled model" in w for w in warnings)
    assert '*"using bundled model"*' in HOOKS.read_text()


# --- build_extra ---------------------------------------------------------------


def test_a_pin_the_checkout_lacks_refuses(harness):
    """A pull that moved the pin, with no doctor run since."""
    vendor = harness.checkout / VENDOR
    deploy_harness.git(vendor, "checkout", "-q", "--orphan", "elsewhere")
    pinned = deploy_harness.git(harness.checkout, "rev-parse", f"HEAD:{VENDOR}")
    (vendor / ".git" / "objects" / pinned[:2] / pinned[2:]).unlink()
    _refused(harness, harness.deploy(), "doctor.sh")


# --- post_build_check, on this checkout and its real venv -----------------------


def _post_build_check(release: Path) -> subprocess.CompletedProcess:
    script = (
        'set -euo pipefail; note() { echo "$*" >&2; }; source "$1"; '
        'release="$2" build=abc; cd "$release"; post_build_check'
    )
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "API_KEY")}
    return subprocess.run(
        ["bash", "-c", script, "_", str(HOOKS), str(release)],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )


@pytest.fixture
def release(tmp_path):
    """This tree as a release: copies of what the check reads, the real venv."""
    for name in ("src", "infra", "scripts", "deploy", "alembic"):
        shutil.copytree(REPO / name, tmp_path / name, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(REPO / "alembic.ini", tmp_path)
    (tmp_path / ".venv").symlink_to(sys.prefix)
    return tmp_path


def test_this_tree_passes_the_post_build_check(release):
    result = _post_build_check(release)
    assert result.returncode == 0, result.stderr


def _break_model(release: Path) -> None:
    (release / MODEL).write_bytes(b"not a model")


def _break_script(release: Path) -> None:
    (release / "infra" / "sweep_cache.py").write_text("import no_such_module\n")


def _break_drift(release: Path) -> None:
    (release / "scripts" / "deploy_drift.py").write_text("import no_drift_module\n")


def _second_head(release: Path) -> None:
    (release / "alembic" / "versions" / "999_fork.py").write_text(
        'revision = "999"\ndown_revision = "021"\nbranch_labels = None\ndepends_on = None\n'
    )


def _no_scripts(release: Path) -> None:
    for unit in (release / "deploy").glob("*.service"):
        text = unit.read_text().replace("python infra/", "python other/")
        unit.write_text(text.replace("python scripts/", "python other/"))


@pytest.mark.parametrize(
    ("break_it", "said"),
    [
        (_break_model, "Error"),
        (_break_script, "no_such_module"),
        (_break_drift, "no_drift_module"),
        (_second_head, "Alembic head"),
        (_no_scripts, "no longer reads them"),
    ],
    ids=["model", "script", "drift", "heads", "no-scripts"],
)
def test_a_broken_release_fails_the_post_build_check(release, break_it, said):
    break_it(release)
    result = _post_build_check(release)
    assert result.returncode != 0
    assert said in result.stderr


def test_the_revision_probe_reads_the_build_as_the_app_does(release):
    """As the core runs it: isolated, from the release's root."""
    probe = subprocess.run(
        ["bash", "-c", 'source "$1"; printf %s "$REVISION_PROBE"', "_", str(HOOKS)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    argv = [str(release / ".venv" / "bin" / "python"), "-I", "-B", "-c", probe]
    for build in ("dev", "0123456789ab"):
        if build != "dev":
            (release / "REVISION").write_text(f"{build}\n")
        out = subprocess.run(argv, cwd=release, capture_output=True, text=True, check=True).stdout
        assert out.strip() == build
