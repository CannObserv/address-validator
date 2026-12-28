"""Pin ci.yml's `gate` job to the repo's own pre-commit definition (#470).

Copied from init-project-fastapi's assets/test-gate-workflow.py
(GITHUB_CI=pre-commit; skills#598, from CannObserv/power-map#761) and adapted
in the ADAPT block only. The Docker Hub and copied-script checks are from
test-ci-workflow.py beside it (gregoryfoster/skills#797, #854, #877), with the
comment above DOCKER_HUB reworded for this repo and COPIED cut to the one
script this repo has. CI runs `pre-commit run --all-files`, the definition
every commit runs, never a hand-copied job list: a list that drifts from
.pre-commit-config.yaml checks something other than what a commit checked, and
still shows green. Derived from the repo, so these fail when the two drift:

- a local `system` hook whose tool no step in the gate job provisions;
- a second gate command, a check run beside it, or a `SKIP=`;
- a job that lets uv re-resolve a stale uv.lock;
- a job with no timeout, or permissions beyond what it needs;
- job names that differ from CI_JOBS, the names ruleset 27848845 requires;
- an image pulled from Docker Hub (gregoryfoster/skills#793), whether the
  workflow names it or scripts/ci_service.sh would pull it (#508);
- a scripts/ci_service.sh edited by hand. One older than the vendored skill's
  only warns, with the command that updates it.

`yaml` is pre-commit's own dependency, so the dev group already carries it.
"""

import hashlib
import re
import shlex
import subprocess
import warnings
from itertools import pairwise
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"
PRE_COMMIT = REPO / ".pre-commit-config.yaml"
# Starts a job's service container from a second registry when the first
# refuses the pull (gregoryfoster/skills#854).
SERVICE = REPO / "scripts" / "ci_service.sh"
VENDORED = "skills-vendor/*/skills/init-project-fastapi/assets"
# The scripts copied from the skill, each with words that every version of it
# has. They tell an edited copy whose marker is gone from a script of the
# repo's own, which is not held to the skill's. To keep an edited copy, put
# this in place of its marker lines, with the reason:
#   # init-project-fastapi-ci-service: this repo's own, <reason>
COPIED = {"ci_service.sh": "gregoryfoster/skills#854"}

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
# announce: 45 s, and it needs Node packages, which the `test` job doesn't have (#521).
EXTRA_CHECKS = {
    "npm run test:js": "vitest: no pre-commit hook runs it",
    "uv run pytest --no-cov tests/a11y/test_a11y_announce.py": "announce: too slow for a hook",
}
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
# When Docker Hub's token service, auth.docker.io, fails, every pull from Docker
# Hub fails at "Initialize containers", before any step runs. A
# required check then goes red having tested nothing, and blocks the merge until
# a re-run (gregoryfoster/skills#793). Credentials don't help: they ask the same
# service. Start a service container with scripts/ci_service.sh, which has two
# other registries to pull from: either one alone can refuse too (#508).
DOCKER_HUB = {
    "docker.io",
    "index.docker.io",
    "registry-1.docker.io",
    "registry.hub.docker.com",
}
# An image this repo pulls from Docker Hub on purpose, the reason beside it.
DOCKER_HUB_ALLOWED: set[str] = set()
HUB_ADVICE = (
    "pulled from Docker Hub, whose auth outages fail the job before any step "
    "runs; start it with scripts/ci_service.sh, or name it in DOCKER_HUB_ALLOWED"
)


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _jobs() -> dict[str, dict]:
    return _workflow()["jobs"]


def _registry(image: str) -> str:
    """Where an image is pulled from, by Docker's reference grammar: the first
    component names a registry only with a `.`, `:` or capital in it, or as
    `localhost` (distribution/reference's splitDockerDomain)."""
    first, slash, _ = image.partition("/")
    named = "." in first or ":" in first or first != first.lower()
    if slash and (named or first == "localhost"):
        return first
    return "docker.io"


def _images() -> list[tuple[str, str]]:
    """Every image a job pulls before its steps run: container, services and
    `docker://` steps, as (where, image)."""
    found = []
    for job_id, job in _jobs().items():
        container = job.get("container")
        if container:
            image = container.get("image") if isinstance(container, dict) else container
            found.append((f"{job_id}.container", image))
        for svc_id, svc in (job.get("services") or {}).items():
            image = svc.get("image") if isinstance(svc, dict) else svc
            found.append((f"{job_id}.services.{svc_id}", image))
        for step in job.get("steps", []):
            uses = str(step.get("uses", ""))
            if uses.startswith("docker://"):
                found.append((f"{job_id}.uses", uses.removeprefix("docker://")))
    # GitHub starts no service, and pulls nothing, for an empty image.
    return [(where, str(image)) for where, image in found if image]


def _asked_images() -> list[tuple[str, str]]:
    """Every `--image` a step gives ci_service.sh, as (where, image). An
    expression reads as `$EXPR`, which the script takes in a tag only. An image
    in a step's own `docker run` or `docker pull` isn't read."""
    found = []
    for job_id, job in _jobs().items():
        for step in job.get("steps", []):
            run = str(step.get("run", ""))
            if SERVICE.name not in run:
                continue
            run = re.sub(r"\$\{\{.*?\}\}", "$EXPR", run).replace("\\\n", " ")
            words = shlex.split(run, comments=True)
            images = [b for a, b in pairwise(words) if a == "--image"]
            found += [(f"{job_id}.{SERVICE.name}", image) for image in images or [""]]
    return found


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


def _unreadable(image: str) -> bool:
    """An expression where the registry is named: nothing in the file says
    where it pulls from. One past the first `/` leaves the registry readable."""
    return "${{" in image.partition("/")[0]


def _from_docker_hub(image: str) -> bool:
    if image in DOCKER_HUB_ALLOWED:
        return False
    return _unreadable(image) or _registry(image) in DOCKER_HUB


def test_no_image_is_pulled_from_docker_hub() -> None:
    pulled, refused = _images(), []
    for where, image in _asked_images():
        # The repo's own script says what it would pull, so an edit to its
        # registries is read too.
        asked = subprocess.run(
            ["bash", str(SERVICE), "--refs", image], capture_output=True, text=True, check=False
        )
        pulled += [(where, ref) for ref in asked.stdout.split()]
        if asked.returncode != 0:
            refused.append(f"{where}: {asked.stderr.strip()}")
    assert not refused, "; ".join(refused)
    hub = []
    for where, image in pulled:
        if _from_docker_hub(image):
            unread = " (can't tell from the file)" if _unreadable(image) else ""
            hub.append(f"{where}: {image}{unread}")
    assert not hub, f"{HUB_ADVICE}: {'; '.join(hub)}"


def _version(text: str, mark: str) -> int:
    """A copied script's version; 0 for one from before it had a marker."""
    found = re.search(rf"(?m)^{mark}: version (\d+)$", text)
    return int(found[1]) if found else 0


@pytest.mark.parametrize("name", sorted(COPIED))
def test_a_copied_script_is_the_skills_own_and_current(name: str) -> None:
    """A copy is never edited here: the next one would drop the edit. A lag
    only warns, so a submodule bump's own pull request stays green, and it's
    seen only where skills-vendor/ is checked out."""
    script = REPO / "scripts" / name
    if not script.is_file():
        pytest.skip(f"no scripts/{name}: no job runs it")
    text = script.read_text(encoding="utf-8")
    mark = f"# init-project-fastapi-{script.stem.replace('_', '-')}"
    if re.search(rf"(?m)^{mark}: this repo's own, [^\s<]", text):
        pytest.skip(f"scripts/{name} is declared this repo's own")
    if mark not in text and COPIED[name] not in text:
        pytest.skip(f"scripts/{name} is not the skill's")
    line = re.compile(rf"(?m)^({mark}-sha256: )(.*)$")
    recorded = line.search(text)
    zeroed = line.sub(rf"\g<1>{'0' * 64}", text)
    digest = hashlib.sha256(zeroed.encode()).hexdigest()
    assert recorded and recorded[2] == digest, (
        f"{name} was edited by hand: restore it from {VENDORED}/{name}, and raise "
        "the change on gregoryfoster/skills. To keep the edit, put this in place of any marker "
        f"lines it has: {mark}: this repo's own, <reason>"
    )
    mine = _version(text, mark)
    for path in sorted(REPO.glob(f"{VENDORED}/{name}")):
        theirs = _version(path.read_text(encoding="utf-8"), mark)
        if theirs > mine:
            has = f"is version {mine}" if mine else "has no version"
            warnings.warn(
                f"scripts/{name} {has}, the vendored skill's is version {theirs}: "
                f"cp {path.relative_to(REPO)} scripts/{name}",
                stacklevel=1,
            )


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
