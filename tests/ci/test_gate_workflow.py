"""Pin ci.yml's `gate` job to the repo's own pre-commit definition (#470).

Copied from init-project-fastapi's assets/test-gate-workflow.py
(GITHUB_CI=pre-commit; skills#598, from CannObserv/power-map#761) and adapted
in the ADAPT block only. CI runs `pre-commit run --all-files`, the definition
every commit runs, never a hand-copied job list: a list that drifts from
.pre-commit-config.yaml checks something other than what a commit checked, and
still shows green. Derived from the repo, so these fail when the two drift:

- a local `system` hook whose tool no step in the gate job provisions;
- a second gate command, a check run beside it, or a `SKIP=`;
- a job that lets uv re-resolve a stale uv.lock;
- a job with no timeout, or permissions beyond what it needs;
- job names that differ from CI_JOBS, the names ruleset 27848845 requires.

`yaml` is pre-commit's own dependency, so the dev group already carries it.
"""

import re
import shlex
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"
PRE_COMMIT = REPO / ".pre-commit-config.yaml"

GATE = "uv run pre-commit run --all-files --show-diff-on-failure"

# ---- ADAPT ------------------------------------------------------------------
# A local hook's first entry word -> the step that puts it on the runner's PATH.
# A remote hook's tool is pre-commit's to install, so only local hooks map.
# `None`: the runner image ships it (bash runs the tests/shell sandbox rigs).
PROVIDERS: dict[str, str | None] = {
    "uv": "astral-sh/setup-uv",
    "npm": "actions/setup-node",
    "npx": "actions/setup-node",
    "bash": None,
}
# Checks the gate job runs beside pre-commit, each with why no hook runs it.
# vitest: a hook would run it on every commit touching admin JS; the issue
# asked for it in CI instead (#470).
EXTRA_CHECKS = {"npm run test:js": "vitest: no pre-commit hook runs it"}
# The required checks' names (job `name:`, else its id). Renaming a job
# silently drops it from ruleset 27848845's required set: the ruleset waits
# for a name no run reports.
CI_JOBS = {"gate", "attest", "test"}
# The host's Ubuntu release. ubuntu-latest moved to 26.04 (pg_dump 18), and
# infra/backup_db.py refuses a pg_dump whose major isn't the server's 16.
RUNNER = "ubuntu-24.04"
# Grants beyond `contents: read`, by job. attest reads the combined status.
EXTRA_PERMISSIONS = {"attest": {("statuses", "read")}}
# -----------------------------------------------------------------------------

# pre-commit 4.4 renamed `system` to `unsupported`; both mean "on the PATH".
SYSTEM = {"system", "unsupported"}
# What may run before the gate: installs, never a check.
PROVISIONING = re.compile(r"^(uv sync( --[\w-]+( [\w.-]+)?)*|npm ci)$")


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _jobs() -> dict[str, dict]:
    return _workflow()["jobs"]


def _run(step: dict) -> str:
    return " ".join(str(step.get("run", "")).split())


def _gate() -> dict:
    """The one job whose steps run pre-commit."""
    gates = [
        job
        for job in _jobs().values()
        if any("pre-commit" in _run(step) for step in job.get("steps", []))
    ]
    assert len(gates) == 1, f"expected one job running pre-commit, found {len(gates)}"
    return gates[0]


def test_ci_runs_the_local_definition_after_provisioning_only() -> None:
    gate_runs = [
        _run(step)
        for job in _jobs().values()
        for step in job.get("steps", [])
        if "pre-commit" in _run(step)
    ]
    assert gate_runs == [GATE], f"expected exactly one `{GATE}`, found {gate_runs}"
    *before, last = _gate()["steps"]
    assert _run(last) == GATE, "the gate command is the job's last step"
    runs = [_run(step) for step in before if "run" in step]
    checks = [r for r in runs if not PROVISIONING.match(r) and r not in EXTRA_CHECKS]
    assert not checks, f"not provisioning, so a second gate: {checks}"
    missing = sorted(set(EXTRA_CHECKS) - set(runs))
    assert not missing, f"EXTRA_CHECKS no longer run in gate: {missing}"


def test_no_hook_is_skipped() -> None:
    """`SKIP=` is a second, hand-kept list of what CI leaves out."""
    assert not re.search(r"\bSKIP\b", WORKFLOW.read_text(encoding="utf-8"))


def test_every_local_system_hook_tool_is_provisioned() -> None:
    config = yaml.safe_load(PRE_COMMIT.read_text(encoding="utf-8"))
    uses = {str(step.get("uses", "")).split("@")[0] for step in _gate()["steps"]}
    missing = []
    for repo in config["repos"]:
        if repo["repo"] != "local":
            continue
        for hook in repo["hooks"]:
            if hook.get("language") not in SYSTEM:
                continue
            tool = shlex.split(hook["entry"])[0]
            if (REPO / tool).is_file():
                continue  # a script in this repo
            if tool in PROVIDERS and PROVIDERS[tool] is None:
                continue  # on the runner image
            if PROVIDERS.get(tool) not in uses:
                step = PROVIDERS.get(tool, "a setup step, and a PROVIDERS entry")
                missing.append(f"{hook['id']}: `{tool}` needs {step}")
    assert not missing, "; ".join(missing)


@pytest.mark.parametrize("job_id", sorted(_jobs()))
def test_every_job_asserts_the_lock(job_id: str) -> None:
    """UV_LOCKED=1 fails on a stale uv.lock. `uv sync --frozen` doesn't: it
    installs the stale lock, and the next `uv run` silently re-locks."""
    job = _jobs()[job_id]
    if not any(_run(step).startswith("uv ") for step in job.get("steps", [])):
        return
    env = {**(_workflow().get("env") or {}), **(job.get("env") or {})}
    assert str(env.get("UV_LOCKED")) == "1", f"{job_id}: set UV_LOCKED: '1'"


def test_jobs_are_bounded_and_least_privileged() -> None:
    assert _workflow().get("permissions") == {"contents": "read"}
    for job_id, job in _jobs().items():
        assert job.get("timeout-minutes"), f"{job_id}: no timeout-minutes"
        allowed = {("contents", "read")} | EXTRA_PERMISSIONS.get(job_id, set())
        granted = set((job.get("permissions") or {}).items())
        assert granted <= allowed, f"{job_id}: grants {sorted(granted - allowed)}"


def test_job_names_are_the_required_checks() -> None:
    names = {job.get("name", job_id) for job_id, job in _jobs().items()}
    assert names == CI_JOBS, f"jobs {sorted(names)}, CI_JOBS {sorted(CI_JOBS)}"


def test_checkouts_bring_the_skill_submodules() -> None:
    """pre-ship.sh and the knob tests read the vendored skills: without the
    submodules they skip, and CI reads green over less than it claims."""
    for job_id, job in _jobs().items():
        for step in job.get("steps", []):
            if str(step.get("uses", "")).startswith("actions/checkout"):
                assert (step.get("with") or {}).get("submodules") == "recursive", job_id


def test_every_job_runs_on_the_hosts_release() -> None:
    runners = {job_id: job.get("runs-on") for job_id, job in _jobs().items()}
    assert set(runners.values()) == {RUNNER}, runners
