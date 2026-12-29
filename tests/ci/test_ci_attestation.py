"""ci.yml's local-gate attestation, evaluated per trigger (#470).

shipping-work's references/attestation.md, in CannObserv/index's job-level
shape: `attest` reads gate/local on push and pull_request, and `test` (the
full suite, Postgres included) skips only for an attested commit on a branch
push or a human, same-repo PR. Everything else runs it: a merge commit on main
(no gate/local), a bot's PR, a fork's, a manual run, the daily schedule.

The `if:`s are evaluated, not pattern-matched, by the small GitHub-expression
evaluator copied from CannObserv/processor's tests/test_ci.py (`_evaluate`),
extended for `!cancelled()`. `test`'s `if:` is also evaluated alone with
`attested` forced to `yes` over every trigger: a whole-run simulation never
reads a status on a tag or a schedule, so dropping those clauses would pass it.
"""

import re
import shlex
from itertools import pairwise
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

from tests.conftest import TEST_CACHE_DSN

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"
REPO = "CannObserv/address-validator"


@pytest.fixture(scope="module")
def ci() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _if(job: dict) -> str:
    """A job's `if:`, unwrapped from `${{ }}` (job level accepts either form)."""
    text = str(job.get("if", "true")).strip()
    found = re.fullmatch(r"\$\{\{(.*)\}\}", text, re.DOTALL)
    return found[1] if found else text


# ---- The evaluator (CannObserv/processor tests/test_ci.py) --------------------
# Literals, dotted context paths (missing ones are null, read as ''), ==, !=,
# !(…), !fn(), &&, ||, parentheses, startsWith and the status functions. GitHub
# compares strings case-insensitively; the values below are written in one
# case, so plain equality agrees.
_TOKEN = re.compile(
    r"\s*(?:(?P<str>'(?:[^']|'')*')|(?P<op>\|\||&&|==|!=|!|\(|\)|,)|(?P<name>[A-Za-z_][\w.-]*))"
)
_PY = {
    "||": " or ",
    "&&": " and ",
    "!": " not ",
    "==": "==",
    "!=": "!=",
    "(": "(",
    ")": ")",
    ",": ",",
}
_LITERALS = {"true": "True", "false": "False", "null": "''"}
# A run that was not cancelled, every earlier job having passed.
_FUNCTIONS = {"startsWith": "_starts_with", "cancelled": "_false", "always": "_true"}
_CALL = re.compile(r"\s*[A-Za-z_]\w*\s*\(")


def _evaluate(expression: str, context: dict) -> bool:
    def lookup(path: str) -> object:
        value: object = context
        for key in path.split("."):
            value = value.get(key, "") if isinstance(value, dict) else ""
        return value

    def starts_with(text: object, prefix: object) -> bool:
        return str(text).lower().startswith(str(prefix).lower())

    out, pos, text = [], 0, expression.strip()
    while pos < len(text):
        found = _TOKEN.match(text, pos)
        assert found and found.end() > pos, f"cannot read {text[pos:]!r}"
        pos = found.end()
        if found["str"] is not None:
            out.append(repr(found["str"][1:-1].replace("''", "'")))
        elif found["op"] is not None:
            # Python's `not` binds looser than `==`, GitHub's `!` tighter: they
            # agree only on a parenthesised operand or a function call.
            rest = text[pos:].lstrip()
            bare = found["op"] == "!" and not (rest.startswith("(") or _CALL.match(rest))
            assert not bare, f"`!` is read only before `(` or a call: {text!r}"
            out.append(_PY[found["op"]])
        elif found["name"] in _LITERALS:
            out.append(_LITERALS[found["name"]])
        elif found["name"] in _FUNCTIONS:
            out.append(_FUNCTIONS[found["name"]])
        else:
            out.append(f"_lookup({found['name']!r})")
    names = {
        "__builtins__": {},
        "_lookup": lookup,
        "_starts_with": starts_with,
        "_false": lambda: False,
        "_true": lambda: True,
    }
    # eval of our own workflow's text, tokenized above: no foreign input.
    return bool(eval("".join(out), names))


@pytest.mark.parametrize(("expression", "expected"), [
    ("github.event_name == 'push'", True),
    ("github.event_name != 'push' || startsWith(github.ref, 'refs/tags/')", False),
    ("!(github.event_name == 'push') || needs.none.outputs.x != 'yes'", True),
    ("github.event.pull_request.user.type == 'Bot'", False),
    ("'it''s' == 'it''s' && true", True),
    ("!cancelled() && github.event_name == 'push'", True),
])  # fmt: skip
def test_the_evaluator_reads_githubs_syntax(expression: str, expected: bool) -> None:
    # Guard the guard: a missing path reads as null, never as an error.
    context = {"github": {"event_name": "push", "ref": "refs/heads/main"}, "needs": {}}
    assert _evaluate(expression, context) is expected


def test_the_evaluator_refuses_a_bare_not() -> None:
    with pytest.raises(AssertionError, match="only before"):
        _evaluate("!github.event_name == 'push'", {"github": {"event_name": "push"}})


# ---- The triggers ------------------------------------------------------------
def _github(event: str, ref: str, *, bot: bool = False, fork: bool = False) -> dict:
    github: dict = {"event_name": event, "ref": ref, "repository": REPO}
    if event == "pull_request":
        github["event"] = {
            "pull_request": {
                "user": {"type": "Bot" if bot else "User"},
                "head": {"repo": {"full_name": "someone/address-validator" if fork else REPO}},
            }
        }
    return github


# (event, ref, bot, fork). push.branches is [main], so a tag push never fires
# ci.yml today; its row holds the tag clause should a tag trigger be added.
TRIGGERS = {
    "push-main": ("push", "refs/heads/main", False, False),
    "push-tag": ("push", "refs/tags/v1.0.0", False, False),
    "dispatch": ("workflow_dispatch", "refs/heads/main", False, False),
    "schedule": ("schedule", "refs/heads/main", False, False),
    "pr-human": ("pull_request", "refs/pull/1/merge", False, False),
    "pr-bot": ("pull_request", "refs/pull/1/merge", True, False),
    "pr-fork": ("pull_request", "refs/pull/1/merge", False, True),
}
# Where an attested commit may skip `test`: the commits a local gate ran on.
SKIPPABLE = {"push-main", "pr-human"}


def _test_runs(ci: dict, trigger: str, *, status: bool) -> bool:
    """Whether `test` runs for one trigger, simulating `attest` as Actions does:
    its output exists only if the job ran."""
    event, ref, bot, fork = TRIGGERS[trigger]
    context = {"github": _github(event, ref, bot=bot, fork=fork), "needs": {}}
    if _evaluate(_if(ci["jobs"]["attest"]), context):
        attested = "yes" if status else "no"
        context["needs"] = {"attest": {"outputs": {"attested": attested}}}
    return _evaluate(_if(ci["jobs"]["test"]), context)


@pytest.mark.parametrize("trigger", sorted(TRIGGERS))
def test_test_runs_on_every_unattested_trigger(ci: dict, trigger: str) -> None:
    assert _test_runs(ci, trigger, status=False)


@pytest.mark.parametrize("trigger", sorted(TRIGGERS))
def test_an_attestation_skips_test_only_where_a_local_gate_ran(ci: dict, trigger: str) -> None:
    assert _test_runs(ci, trigger, status=True) is (trigger not in SKIPPABLE)


@pytest.mark.parametrize("trigger", sorted(TRIGGERS))
def test_tests_if_alone_with_attested_forced_yes(ci: dict, trigger: str) -> None:
    """Every clause of `test`'s `if:` is load-bearing on its own."""
    event, ref, bot, fork = TRIGGERS[trigger]
    context = {
        "github": _github(event, ref, bot=bot, fork=fork),
        "needs": {"attest": {"outputs": {"attested": "yes"}}},
    }
    assert _evaluate(_if(ci["jobs"]["test"]), context) is (trigger not in SKIPPABLE)


def test_a_failed_or_skipped_attest_never_skips_test(ci: dict) -> None:
    """`needs` adds an implicit success(): without `!cancelled()` a failed status
    read would skip `test` instead of running it."""
    test = ci["jobs"]["test"]
    assert test["needs"] == "attest"
    assert _if(test).strip().startswith("!cancelled() && (")


def test_attest_reads_the_heads_combined_status(ci: dict) -> None:
    attest = ci["jobs"]["attest"]
    assert attest["permissions"] == {"contents": "read", "statuses": "read"}
    assert attest["outputs"] == {"attested": "${{ steps.attest.outputs.attested }}"}
    (step,) = attest["steps"]
    assert step["id"] == "attest"
    assert step["env"]["HEAD"] == "${{ github.event.pull_request.head.sha || github.sha }}"
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    run = step["run"]
    assert "commits/$HEAD/status?per_page=100" in run
    assert '.context == "gate/local" and .state == "success"' in run
    assert '"$GITHUB_OUTPUT"' in run
    assert "${{" not in run, "inputs come through env, never an expression in run:"


def test_test_runs_the_whole_suite_against_postgres(ci: dict) -> None:
    """No marker filter (it would drop the integration tier) and no --no-cov
    (the 80% floor holds on every run that is not attested)."""
    test = ci["jobs"]["test"]
    runs = [" ".join(s.get("run", "").split()) for s in test["steps"]]
    pytest_runs = [r for r in runs if "pytest" in r]
    assert pytest_runs == ["uv run pytest -rs"]
    assert "uv run alembic upgrade head" in runs


def test_postgres_starts_from_a_step_before_anything_needs_it(ci: dict) -> None:
    """`services:` takes one image, so one registry's refusal fails the job
    before any step (#508). The suite connects with TEST_CACHE_DSN, so the
    container is held to it."""
    with_services = sorted(job_id for job_id, job in ci["jobs"].items() if "services" in job)
    assert not with_services, f"start it with scripts/ci_service.sh: {with_services}"
    steps = ci["jobs"]["test"]["steps"]
    ids = [step.get("id") for step in steps]
    runs = [step.get("run", "") for step in steps]
    start = ids.index("postgres")
    assert start < runs.index("uv run alembic upgrade head")
    words = shlex.split(runs[start])
    assert words[:2] == ["bash", "$GITHUB_WORKSPACE/scripts/ci_service.sh"]
    options = list(pairwise(words))
    assert ("--image", "postgres:16") in options
    assert ("--name", "postgres") in options
    dsn = urlsplit(TEST_CACHE_DSN)
    assert ("--publish", f"{dsn.port or 5432}:5432") in options
    assert {value for option, value in options if option == "--env"} == {
        f"POSTGRES_USER={dsn.username}",
        f"POSTGRES_PASSWORD={dsn.password}",
        f"POSTGRES_DB={dsn.path.removeprefix('/')}",
    }


def test_the_postgres_log_names_the_lock_a_stuck_test_waits_on(ci: dict) -> None:
    """Postgres 16 leaves log_lock_waits off, and its log then says nothing of
    the lock (gregoryfoster/skills#919). Set before any step connects."""
    steps = ci["jobs"]["test"]["steps"]
    runs = [step.get("run", "") for step in steps]
    setters = [i for i, run in enumerate(runs) if "log_lock_waits" in run]
    assert len(setters) == 1, f"expected one step to set log_lock_waits, found {len(setters)}"
    start = [step.get("id") for step in steps].index("postgres")
    assert start < setters[0] < runs.index("uv run alembic upgrade head")
    words = shlex.split(runs[setters[0]])
    assert words[:4] == ["docker", "exec", "postgres", "psql"]
    options = list(pairwise(words))
    assert ("-U", urlsplit(TEST_CACHE_DSN).username) in options
    assert ("-v", "ON_ERROR_STOP=1") in options, "psql exits 0 on a refused -c without it"
    # Each its own -c: ALTER SYSTEM can't run in the transaction one -c makes.
    assert [value for option, value in options if option == "-c"] == [
        "ALTER SYSTEM SET log_lock_waits = on",
        "SELECT pg_reload_conf()",
    ]


def test_a_run_that_did_not_pass_prints_the_postgres_log_last(ci: dict) -> None:
    """`services:` printed it when the job ended; a step has to ask. Not
    failure(): a job that reaches timeout-minutes is cancelled, and failure()
    is false there (#528)."""
    last = ci["jobs"]["test"]["steps"][-1]
    assert last["run"] == "docker logs postgres"
    assert _if(last).strip() == "!success() && steps.postgres.outcome == 'success'"


def test_triggers_and_concurrency(ci: dict) -> None:
    on = ci[True]  # YAML 1.1 reads the bare key `on` as a boolean
    assert on["push"]["branches"] == ["main"]
    assert on["pull_request"]["branches"] == ["main"]
    assert "workflow_dispatch" in on
    assert on["schedule"][0]["cron"]
    group = ci["concurrency"]["group"]
    assert "'schedule'" in group and "'dispatch'" in group, "schedule shares a group"
