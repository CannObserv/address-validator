"""The patching-hosts knob reads clean and keeps the decisions it records (#311).

``.skills/patching-hosts`` tells the vendored ``patching-hosts`` skill what only
this repo's owner knows. **A malformed line makes the host report-only**, which
reads as "nothing to do" at the next weekly run rather than as an error, so the
skill's own reader is run here. It ships in a submodule CI doesn't initialise:
off this host that is a skip, on it a failure. The rest are pure parses.

Shape from CannObserv/broker's ``tests/deploy/test_patching_knob.py``.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import shlex
import socket
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
KNOB = REPO_ROOT / ".skills" / "patching-hosts"
READ_KNOB = REPO_ROOT / "skills" / "patching-hosts" / "scripts" / "read-knob.sh"
INFRA = REPO_ROOT / "infra"
DEPLOY = REPO_ROOT / "deploy"
APT_PREFS = DEPLOY / "apt-preferences.d" / "address-validator"
APT_PREFS_INSTALLED = Path("/etc/apt/preferences.d/address-validator")
HOST = "address-validator"
DEPLOY_ROOT = "/srv/address-validator/live"

PUBLIC_CALLERS = {"CannObserv/power-map", "CannObserv/wslcb-licensing-tracker"}
FOLLOWED = {
    "deb.nodesource.com": {"nodejs"},
    "pkgs.tailscale.com": {"tailscale", "tailscale-archive-keyring"},
    "cli.github.com": {"gh"},
}
#: The gh origin (#489): installed together, or the origin is unpinned or unsigned.
GH_PREFS = DEPLOY / "apt-preferences.d" / "github-cli"
GH_SOURCE = DEPLOY / "apt-sources.d" / "github-cli.sources"
GH_KEY = DEPLOY / "apt-keyrings" / "githubcli-archive-keyring.asc"
GH_INSTALLED = {
    GH_PREFS: Path("/etc/apt/preferences.d/github-cli"),
    GH_SOURCE: Path("/etc/apt/sources.list.d/github-cli.sources"),
    GH_KEY: Path("/etc/apt/keyrings/githubcli-archive-keyring.asc"),
}


def _directives() -> list[list[str]]:
    """Each directive line's words. ``#`` opens a comment at a line's start or
    after whitespace (knob.md), so a command keeps a bare ``#``."""
    lines = []
    for raw in KNOB.read_text().splitlines():
        words = []
        for word in raw.split():
            if word.startswith("#"):
                break
            words.append(word)
        if words:
            lines.append(words)
    return lines


def _named(directive: str) -> list[list[str]]:
    return [words[1:] for words in _directives() if words[0] == directive]


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def _span(hhmm_range: str) -> tuple[int, int]:
    start, end = hhmm_range.split("-")
    return _minutes(start), _minutes(end)


def _on_two_days(hhmm_range: str) -> tuple[int, int]:
    """Minutes from the start day's midnight; an end before its start runs past
    midnight (knob.md), so it lands on the second day."""
    start, end = _span(hhmm_range)
    return start, end if end > start else end + 24 * 60


def _in_window(window: str, lo: int, hi: int) -> bool:
    """Whether a daily span of minutes [lo, hi) meets a window: the day
    before's (a wrapping span reaches into the window's day), the window's
    own, and the next."""
    w_lo, w_hi = _on_two_days(window)
    return any(lo + day < w_hi and hi + day > w_lo for day in (-24 * 60, 0, 24 * 60))


def _overlaps(window: str, quiet: str) -> bool:
    return _in_window(window, *_on_two_days(quiet))


def _read_knob() -> dict:
    """The vendored skill's own reading of the knob, as JSON."""
    if not READ_KNOB.is_file():
        if socket.gethostname() == HOST:
            pytest.fail(f"{READ_KNOB} missing on the host: run bash .skills/doctor.sh")
        pytest.skip("patching-hosts submodule not initialised")
    out = subprocess.run(
        ["bash", str(READ_KNOB), "--config", str(KNOB), "--host", HOST],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return json.loads(out)


def test_the_knob_reads_clean() -> None:
    knob = _read_knob()
    assert knob["findings"] == []
    assert knob["report_only"] is False, knob["report_only_reasons"]
    assert knob["class"]["value"] == "production"
    assert knob["posture"]["value"] == "scheduled"


# Out-of-cycle windows, (weekday, range) -> the issue that removes the line when
# it closes. A bulletin's one-origin lane needs one (#345 used Fri 14:15-23:59).
TEMPORARY_WINDOWS: dict[tuple[str, str], int] = {}


def test_the_cadence_is_weekly() -> None:
    """Weekly (#272, 2026-11-06). Also the grammar's default; stated so the
    knob says what it does."""
    assert _named("cadence") == [["weekly"]]


def test_the_window_is_the_owners_and_in_utc() -> None:
    """Tuesday 15:15-23:30 UTC (#479; Thu 18:00-21:00 before, #272): the
    cohort operator's patch day, whose planner takes a window opening at or
    after 12:00Z and closing by 12:00Z next day. Owner-attended runs sit in
    Pacific working hours (07:15-15:30 PST, 08:15-16:30 PDT). UTC, so DST
    moves only its Pacific reading. Any other window is a declared temporary
    one."""
    windows = [tuple(words) for words in _named("window")]
    assert windows[0] == ("Tue", "15:15-23:30")
    start, end = _span(windows[0][1])
    assert _minutes("12:00") <= start < end, "opens before 12:00Z, or wraps past midnight"
    assert set(windows[1:]) == set(TEMPORARY_WINDOWS)


def test_no_image_owner_line() -> None:
    """The image repo is private; this one is public (gregoryfoster/skills#350)."""
    assert _named("image-owner") == []


# Frequent probes: a timer that fires every hour or less can't sit inside a quiet
# range, and a liveness probe shouldn't stand down for the window, where the
# service it watches is restarted on purpose. So each is declared here with its
# reason, and held to a class contract instead (the tests below): monotonic,
# keeping its cadence, restarting nothing, and its miss threshold sized so
# a deliberate restart never alerts. Every other timer is a scheduled job, still
# bound by the quiet-range rule.
FREQUENT_PROBES = {
    "address-validator-libpostal-probe.timer": (
        "#256: libpostal answering, every 2 min. Reads one synthetic /parse; "
        "a quiet range or a window stand-down would blind it exactly when the "
        "patch run restarts the sidecar"
    ),
    "address-validator-liveness.timer": (
        "#255: co-status check-in, every 5 min. Reads /api/v2/health; co-status's "
        "deadline is the monitor's interval, so a quiet range would page, and its "
        "20 s retry rides out the patch run's restarts"
    ),
    "address-validator-drift.timer": (
        "#485: co-status check-in, hourly. Reads GitHub and this host's unit files, "
        "never a service, so a restart can't alert it; a quiet range would leave two "
        "check-ins missing, which pages"
    ),
}
# The patching-hosts restarter scan's own pattern (probe.sh RESTART_RE): a
# script line matching it makes its unit a restarter the knob must declare.
SKILL_RESTART_RE = re.compile(r"systemctl[^#]*(start|restart|try-restart|reload-or-restart)")
# The longest deliberate libpostal restart a patch run may cause. Measured
# 4-7 s accept-to-answer (2026-09-29 boot, two 2026-09-30 restarts); the margin
# is for a docker package upgrade restarting the daemon, which is unmeasured.
LIBPOSTAL_RESTART_SECONDS = 120
LIBPOSTAL_PROBE = INFRA / "libpostal-probe.sh"
# The longest deliberate address-validator outage the liveness retry must ride
# out. Measured ~4 s restart-to-listening (2026-10-19) and the boot's ~6 s 503
# (2026-09-29); the margin is for a restart that waits on in-flight requests.
API_RESTART_SECONDS = 10
LIVENESS = INFRA / "address-validator-liveness.sh"


def _seconds(span: str) -> int:
    """A plain systemd time span: ``30``, ``30s``, ``2min``, ``1h``."""
    match = re.fullmatch(r"(\d+)\s*(s|sec|m|min|h)?", span.strip())
    assert match, f"time span this test can't read: {span}"
    unit = {"m": 60, "min": 60, "h": 3600}.get(match.group(2) or "s", 1)
    return int(match.group(1)) * unit


def _setting(path: Path, key: str) -> list[str]:
    return re.findall(rf"^{key}=(.*)$", path.read_text(), re.M)


def test_every_timer_fires_inside_a_quiet_range_and_outside_the_window() -> None:
    """A new timer, or a moved one, that lands in the window goes red here."""
    quiet = [_span(words[0]) for words in _named("quiet") if len(words) == 1]
    windows = [words[1] for words in _named("window")]
    timers = sorted(t for t in DEPLOY.glob("*.timer") if t.name not in FREQUENT_PROBES)
    assert timers
    for timer in timers:
        calendars = _setting(timer, "OnCalendar")
        assert calendars, f"{timer.name} has no OnCalendar= this test can read"
        for calendar in calendars:
            clock = re.search(r"(\d{2}:\d{2})", calendar)
            assert clock, f"{timer.name}: OnCalendar={calendar} names no HH:MM"
            at = _minutes(clock.group(1))
            inside = any(start <= at < end for start, end in quiet)
            assert inside, f"{timer.name} fires outside every quiet range"
            for window in windows:
                assert not _in_window(window, at, at + 1), f"{timer.name} fires inside {window}"


CANONICAL_GC_TIMER = Path("/usr/local/lib/systemd/system/cannobserv-disk-gc.timer")


def test_the_canonical_disk_gc_fires_inside_a_quiet_range() -> None:
    """Provisioner's GC timer (#326) isn't in deploy/, so the test above can't see
    it. Its whole span, OnCalendar= plus RandomizedDelaySec=, must sit in one
    quiet range: an update that moved it goes red on the host."""
    if socket.gethostname() != HOST:
        pytest.skip("host state")
    if not CANONICAL_GC_TIMER.exists():
        pytest.skip(f"{CANONICAL_GC_TIMER} not installed (maintaining-host-disk)")
    quiet = [_span(words[0]) for words in _named("quiet") if len(words) == 1]
    windows = [words[1] for words in _named("window")]
    (calendar,) = _setting(CANONICAL_GC_TIMER, "OnCalendar")
    clock = re.search(r"(\d{2}:\d{2})", calendar)
    assert clock, f"OnCalendar={calendar} names no HH:MM"
    start = _minutes(clock.group(1))
    delays = _setting(CANONICAL_GC_TIMER, "RandomizedDelaySec")
    last = start + (_seconds(delays[0]) // 60 if delays else 0)
    assert any(lo <= start and last < hi for lo, hi in quiet), (
        f"cannobserv-disk-gc.timer's {start}-{last} min spans no single quiet range"
    )
    for window in windows:
        assert not _in_window(window, start, last + 1), (
            f"cannobserv-disk-gc.timer fires inside {window}"
        )


def test_each_frequent_probe_is_a_timer_with_a_reason() -> None:
    """No stale entry: a removed or renamed probe can't keep an exemption."""
    for name, reason in FREQUENT_PROBES.items():
        assert (DEPLOY / name).is_file(), name
        assert reason.strip(), name


@pytest.mark.parametrize("name", sorted(FREQUENT_PROBES))
def test_a_frequent_probe_is_monotonic_and_keeps_its_cadence(name: str) -> None:
    """No ``OnCalendar=``: one would make it a scheduled job, which the quiet
    rule binds. Its run is bounded below its interval: ``OnUnitActiveSec=``
    counts from a run's start, so one that outlasted it would start the next
    straight after, and misses would land closer than the sizing assumes."""
    timer = DEPLOY / name
    service = timer.with_suffix(".service")
    assert _setting(timer, "OnCalendar") == [], f"{name}: a scheduled job, not a probe"
    (interval,) = _setting(timer, "OnUnitActiveSec")
    (timeout,) = _setting(service, "TimeoutStartSec")
    assert _seconds(timeout) < _seconds(interval), f"{service.name}: a run can outlast its interval"


def _code_lines(script: Path) -> list[str]:
    """A script's lines without comments or, for Python, docstrings: the backup's
    usage docstring names ``systemctl start``, and it isn't a call."""
    lines = dict(enumerate(script.read_text().splitlines(), start=1))
    if script.suffix == ".py":
        for node in ast.walk(ast.parse(script.read_text())):
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
                for number in range(node.lineno, node.end_lineno + 1):
                    lines.pop(number, None)
    return [ln for ln in lines.values() if not ln.lstrip().startswith("#")]


# The scan can't follow the release wrapper (#485), so the knob excepts these by
# a glob, which would cover a unit added later that does restart something. The
# tests below read what the scan can't.
EXCEPTED_UNITS = sorted(DEPLOY.glob("address-validator-*.service"))
# The one unit that names no script: it runs a module, then alembic.
MODULE_UNITS = {"address-validator-migrate@.service"}


def test_the_wrapped_units_are_excepted_as_restarters() -> None:
    excepted = {words[0] for words in _named("exception") if words[0].startswith("not-restarter:")}
    assert excepted == {
        "not-restarter:address-validator-unit-failure@.service",
        "not-restarter:address-validator-*.service",
    }


@pytest.mark.parametrize("service", EXCEPTED_UNITS, ids=lambda p: p.name)
def test_no_excepted_unit_restarts_a_service(service: Path) -> None:
    exec_lines = re.findall(r"^Exec\w*=(.*)$", service.read_text(), re.M)
    assert exec_lines
    for line in exec_lines:
        assert not SKILL_RESTART_RE.search(line), f"{service.name}: {line}"
    scripts = [w for ln in exec_lines for w in ln.split() if w.startswith(("infra/", "scripts/"))]
    assert scripts or service.name in MODULE_UNITS, f"{service.name}: no script to read"
    for name in scripts:
        hits = [ln for ln in _code_lines(REPO_ROOT / name) if SKILL_RESTART_RE.search(ln)]
        assert hits == [], f"{name} reads as a restarter: {hits}"


def test_the_restart_pattern_matches_the_vendored_scan() -> None:
    """SKILL_RESTART_RE is a copy: a skill bump that widened the scan's pattern
    would otherwise leave this test green while the real scan reports a probe
    as an undeclared ``restarter:``."""
    probe = REPO_ROOT / "skills" / "patching-hosts" / "scripts" / "probe.sh"
    if not probe.is_file():
        if socket.gethostname() == HOST:
            pytest.fail(f"{probe} missing on the host: run bash .skills/doctor.sh")
        pytest.skip("patching-hosts submodule not initialised")
    (vendored,) = re.findall(r"^RESTART_RE='(.*)'$", probe.read_text(), re.M)
    assert vendored == SKILL_RESTART_RE.pattern


def test_a_libpostal_restart_never_alerts() -> None:
    """An outage of D seconds spans at most ``D // interval + 1`` probe runs, so
    it reaches MISSES_TO_ALERT only if ``D >= (misses - 1) * interval``."""
    (misses,) = re.findall(r"^MISSES_TO_ALERT=(\d+)$", LIBPOSTAL_PROBE.read_text(), re.M)
    (interval,) = _setting(DEPLOY / "address-validator-libpostal-probe.timer", "OnUnitActiveSec")
    assert (int(misses) - 1) * _seconds(interval) > LIBPOSTAL_RESTART_SECONDS


def test_the_libpostal_probe_watches_a_real_unit() -> None:
    """``systemctl is-active`` prints ``inactive`` for a unit that isn't loaded,
    so a renamed or dropped sidecar unit would stand the probe down every tick,
    at info: blind, silently."""
    (unit,) = re.findall(r"^UNIT=(\S+)$", LIBPOSTAL_PROBE.read_text(), re.M)
    assert (DEPLOY / unit).is_file(), unit
    assert [unit] in _named("service"), f"{unit} is no knob service line"


def test_the_libpostal_probe_and_the_patch_health_check_agree() -> None:
    """One synthetic URL for both, so a patch run's health line and the probe
    can't disagree about what answering means."""
    (url,) = re.findall(r"^URL='(.*)'$", LIBPOSTAL_PROBE.read_text(), re.M)
    assert any(url in " ".join(words) for words in _named("health")), url


def _liveness(name: str) -> int:
    (value,) = re.findall(rf"^{name}=(\d+)$", LIVENESS.read_text(), re.M)
    return int(value)


def test_an_api_restart_never_alerts() -> None:
    """The retry outlasts a restart, and the attempt cap can't cut it short when
    every attempt is refused at once."""
    retry = _liveness("RETRY_SECONDS")
    assert retry > API_RESTART_SECONDS
    assert _liveness("MAX_ATTEMPTS") * _liveness("RETRY_INTERVAL") >= retry


def test_a_liveness_run_is_bounded_by_its_unit() -> None:
    """The retry, plus one hung attempt past it, plus co-status's /health and
    check-in, fits TimeoutStartSec=; a timed-out run fires OnFailure=."""
    worst = (
        _liveness("RETRY_SECONDS") + 2 * _liveness("PROBE_MAX_TIME") + _liveness("CHECKIN_MAX_TIME")
    )
    (timeout,) = _setting(DEPLOY / "address-validator-liveness.service", "TimeoutStartSec")
    assert worst < _seconds(timeout)


def test_the_liveness_probe_and_the_patch_health_check_agree() -> None:
    """One health URL for both, so a patch run's health line and the check-in
    can't disagree about what healthy means."""
    (url,) = re.findall(r"^HEALTH_URL='(.*)'$", LIVENESS.read_text(), re.M)
    assert any(url in " ".join(words) for words in _named("health")), url


def test_quiet_ranges_never_overlap_a_window() -> None:
    """The skill refuses any step that overlaps a quiet range, and the cohort's
    operator doesn't wait one out (#476), so one inside the window would stop a
    cycle at its first step. Wrap-aware (knob.md: an end before its start runs
    past midnight)."""
    for words in _named("window"):
        for quiet in _named("quiet"):
            assert not _overlaps(words[1], quiet[0]), (quiet, words)


@pytest.mark.parametrize(
    ("window", "quiet", "overlaps"),
    [
        ("15:15-23:30", "13:25-15:15", False),
        ("15:15-23:30", "02:30-06:15", False),
        ("15:15-07:25", "02:30-06:15", True),
        ("23:00-01:00", "23:30-00:30", True),
        ("23:00-01:00", "00:15-00:45", True),
        ("01:00-02:00", "23:30-01:30", True),
        ("01:00-02:00", "23:30-00:30", False),
        ("12:00-14:00", "13:25-15:15", True),
    ],
)
def test_the_overlap_check_reads_wrapping_ranges(window: str, quiet: str, overlaps: bool) -> None:
    assert _overlaps(window, quiet) is overlaps


def test_a_timer_inside_a_wrapping_window_is_seen() -> None:
    """A dated window may wrap (#478's ran 20:00-02:30): the 02:00 minute is in
    it, the 02:30 backup's isn't."""
    assert _in_window("20:00-02:30", _minutes("02:00"), _minutes("02:01"))
    assert not _in_window("20:00-02:30", _minutes("02:30"), _minutes("02:31"))


PROVIDER_SOURCES = {
    "usps_client.py": r'^_DEFAULT_API_BASE = "https://([^/"]+)"$',
    "google_client.py": r'^_VALIDATE_URL = "https://([^/"]+)/',
}
VALIDATION_SRC = REPO_ROOT / "src" / "address_validator" / "services" / "validation"


def test_a_health_line_resolves_each_providers_public_name() -> None:
    """#482: tailscaled can lose every public name while tailnet names resolve
    (docs/TAILNET.md, #450). The other health lines are local and the recovery
    line is usually a cache hit, so only this one sees it. A resolver query, so
    safe on every probe (gregoryfoster/skills#423); the hosts are src/'s own."""
    hosts = []
    for name, pattern in PROVIDER_SOURCES.items():
        (host,) = re.findall(pattern, (VALIDATION_SRC / name).read_text(), re.M)
        hosts.append(host)
    expected = " && ".join(f"getent ahostsv4 {h} >/dev/null" for h in hosts)
    assert [expected] == [" ".join(w) for w in _named("health") if w[0] == "getent"]


def test_no_session_adj_exception() -> None:
    """#481: since exe-init's new generation (2026-12-08, #465) a session's chain
    reads adj 0 below the agent, and an operator run arrives through tailscaled
    (adj 0), so the exception excepted nothing. If exe.dev reverts, the finding
    should come back loudly."""
    assert "session:adj" not in {words[0] for words in _named("exception")}


FORBIDDEN_IN_COMMANDS = (
    "sudo",
    "runuser",
    "su ",
    "X-API-Key",
    "API_KEY",
    "postgresql://",
    "PGPASSWORD",
)


def test_no_knob_command_escalates_or_holds_a_secret() -> None:
    """``health``/``recovery``/``inflight`` run as the invoking user by design; a
    ``sudo`` in one hands root to whoever commits the knob. The API key is read
    by the recovery check from the env file, never written here."""
    commands = [
        " ".join(words) for words in _named("health") + _named("recovery") + _named("inflight")
    ]
    assert commands
    for command in commands:
        for word in FORBIDDEN_IN_COMMANDS:
            assert word not in command, f"{word!r} in a knob command: {command}"


def test_recovery_is_proved_not_just_liveness() -> None:
    """The app fails open while Postgres is down (#235), so a ``recovery`` line
    proves the database path came back. It writes audit rows and can spend a
    provider call, so it is never a ``health`` line, which every probe runs
    (gregoryfoster/skills#423)."""
    script = "infra/patching_recovery_check.py"
    recovery = [shlex.split(" ".join(words)) for words in _named("recovery")]
    assert recovery == [
        [
            f"{DEPLOY_ROOT}/.venv/bin/python",
            f"{DEPLOY_ROOT}/infra/patching_recovery_check.py",
        ]
    ]
    assert (INFRA / "patching_recovery_check.py").is_file()
    health = [shlex.split(" ".join(words)) for words in _named("health")]
    assert not any(w.endswith(script) for c in health for w in c)
    assert any("/api/v2/health" in " ".join(c) for c in health)


# wslcb-licensing-tracker's timers run on America/Los_Angeles time (UTC-7 in
# PDT, UTC-8 in PST); the knob is UTC, so each call must sit in a quiet range at
# both offsets. Pacific (hour, minute) -> what calls.
WSLCB_CALLS_PT = {(0, 30): "scraper backfill", (6, 30): "scraper backfill", (2, 0): "validation"}


@pytest.mark.parametrize("offset_hours", [7, 8], ids=["PDT", "PST"])
def test_wslcb_calls_fall_in_a_quiet_range_in_both_dst_offsets(offset_hours: int) -> None:
    quiet = [_span(words[0]) for words in _named("quiet") if len(words) == 1]
    for (hour, minute), what in WSLCB_CALLS_PT.items():
        at = ((hour + offset_hours) % 24) * 60 + minute
        assert any(start <= at and at + 30 <= end for start, end in quiet), (
            f"wslcb {what} at {hour:02d}:{minute:02d} PT ({at // 60:02d}:{at % 60:02d} UTC) "
            "has no quiet range covering its first 30 min"
        )


def test_the_datastore_is_the_production_database_only() -> None:
    assert _named("datastore") == [["postgres", "postgresql@16-main", "address_validator"]]
    excepted = {words[0] for words in _named("exception")}
    assert "database:address_validator_test" in excepted
    # The backup rehearsal's standing restore target (#240).
    assert "database:address_validator_test_rehearsal" in excepted


def test_the_recovery_point_is_the_nightly_backup() -> None:
    """recovery-point.sh starts this unit instead of writing its own PII dump
    (#240), and names the object it uploaded by the line's ``object=`` (#490)."""
    assert _named("backup") == [
        ["address-validator-backup.service", "postgresql@16-main", f"object={BACKUP_OBJECT_ERE}"]
    ]
    assert (DEPLOY / "address-validator-backup.service").is_file()


# The backup line's object= ERE (#490): one capture group, the uploaded dump's
# name without its bucket, <host>/<ts>.dump, the form provisioner's
# offnode backup-log records (CannObserv/provisioner#315).
BACKUP_OBJECT_ERE = r"backup[[:space:]]uploaded:[[:space:]]gs://[^/]+/([^[:space:]]+\.dump)"


def _module_constant(path: Path, name: str) -> str:
    """A module-level string constant, read without importing the module
    (backup_db.py pulls in google-cloud; this file stays a pure parse)."""
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in node.targets
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{path.name} has no {name}")


def _backup_log_line(outcome: str, bucket: str, stamp: str) -> str:
    """The line a finished backup run puts in its journal, from backup_db.py's
    own format strings, so a change to them goes red here."""
    script = INFRA / "backup_db.py"
    key = f"{HOST}/{stamp}{_module_constant(script, 'OBJECT_SUFFIX')}"
    message = _module_constant(script, "DONE_LOG_FORMAT") % (
        outcome,
        f"gs://{bucket}/{key}",
        3242305,
        "0" * 64,
        "022",
    )
    line_format = _module_constant(INFRA / "journal_logging.py", "FORMAT")
    return line_format % {"levelname": "INFO", "message": message}


def _ere_capture(ere: str, line: str) -> str | None:
    """What the ERE's group captures, as recovery-point.sh reads it: bash's
    ``[[ =~ ]]``, never a translation to Python's re (no ``[[:space:]]``)."""
    result = subprocess.run(
        [
            "bash",
            "-c",
            'if [[ $2 =~ $1 ]]; then printf %s "${BASH_REMATCH[1]}"; else exit 1; fi',
            "_",
            ere,
            line,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout if result.returncode == 0 else None


def test_the_backup_object_ere_names_the_uploaded_dump() -> None:
    stamp = datetime(2026, 12, 17, 2, 30, 19, tzinfo=UTC).strftime(
        _module_constant(INFRA / "backup_db.py", "KEY_TIME_FORMAT")
    )
    line = _backup_log_line("uploaded", "some-bucket", stamp)
    assert _ere_capture(BACKUP_OBJECT_ERE, line) == f"{HOST}/20261217T023019Z.dump"


def test_the_backup_object_ere_takes_no_other_outcome() -> None:
    """``unchanged`` (a same-second retry) and a failure name no new object;
    a miss records ``object_not_found`` and the bulk refuses, the safe side."""
    unchanged = _backup_log_line("unchanged", "some-bucket", "20261217T023019Z")
    assert _ere_capture(BACKUP_OBJECT_ERE, unchanged) is None
    failed = "ERROR: backup failed: gs://some-bucket/address-validator/x.dump already exists"
    assert _ere_capture(BACKUP_OBJECT_ERE, failed) is None


def test_the_vendored_reader_takes_the_backup_object() -> None:
    (backup,) = _read_knob()["backup"]
    assert backup["object"] == BACKUP_OBJECT_ERE


# The patch-due check's co-status monitor (#480, skills due.md):
# co-address-validator-patch-due, tenant co-address-validator-live (CannObserv/status#211).
PATCH_DUE_MONITOR = "01MA4XAJ00TX24VHJX4HXS6PZF"
PATCH_DUE_KEY = "/etc/patching-hosts/status-checkin.key"


def test_the_patch_due_line_names_the_monitor_only() -> None:
    """No key file or URL on the line: the key is due.md's default path, a
    copy of the tenant key (docs/TIMERS.md), and the URL co-status's base."""
    assert _named("patch-due") == [[PATCH_DUE_MONITOR]]


def test_the_patch_due_check_reads_the_default_key() -> None:
    due = _read_knob()["patch_due"]
    assert due["monitor"] == PATCH_DUE_MONITOR
    assert due["key_file"] == PATCH_DUE_KEY
    assert due["url"] == "http://status:9000/api/v1/monitors"


# The daily report to the cohort's inventory service (#495, skills report.md).
# The cohort planner reads it at its launch, and plans no host without one.
REPORT_URL = "http://provisioner:9000"
REPORT_KEY = "/etc/patching-hosts/inventory-key"
REPORT_AT = "11:40"
PLANNER_LAUNCH = "12:00"
# Timer delay (5 min) plus the unit's TimeoutStartSec= (15 min), per report.md.
REPORT_LEAD_MINUTES = 20


def test_the_report_line_names_this_vm() -> None:
    """The VM name is exe.dev's, the one the inventory key was minted for. The
    URL is the tailnet's short service name: no tailnet domain in a public repo."""
    assert _named("report") == [[HOST, REPORT_URL, REPORT_KEY, "at", REPORT_AT]]


def test_the_report_lands_before_the_planner_launches() -> None:
    """Read from the knob, so a time moved there without its lead goes red."""
    ((*_, at),) = _named("report")
    assert _minutes(at) + REPORT_LEAD_MINUTES <= _minutes(PLANNER_LAUNCH)


def test_the_vendored_reader_takes_the_report_line() -> None:
    report = _read_knob()["report"]
    assert report["vm"] == HOST
    assert report["url"] == REPORT_URL
    assert report["key_file"] == REPORT_KEY
    assert report["at"] == REPORT_AT


def test_run_records_go_to_this_repo() -> None:
    """#495: the operator posts each run's record here. Caller notices don't
    follow it: a session run posts them to each caller's own repo (owner,
    2026-12-23), as the knob's comment says."""
    assert _named("records") == [["CannObserv/address-validator"]]


def test_the_services_are_the_app_and_its_docker_sidecar() -> None:
    assert _named("service") == [["address-validator.service"], ["libpostal.service"]]


def test_the_callers_are_the_public_ones() -> None:
    assert {words[0] for words in _named("caller")} == PUBLIC_CALLERS


def test_each_third_party_origin_is_followed_and_tailscale_is_its_own_step() -> None:
    assert {words[0]: words[1] for words in _named("origin")} == dict.fromkeys(FOLLOWED, "follow")
    assert ["tailscale", "tailscale"] in _named("hold")


def _pin_records(text: str) -> list[dict[str, str]]:
    records = []
    for block in re.split(r"\n\s*\n", text):
        lines = [ln for ln in block.splitlines() if ":" in ln and not ln.startswith("#")]
        fields = dict(ln.split(":", 1) for ln in lines)
        if fields:
            records.append({k.strip(): v.strip() for k, v in fields.items()})
    return records


def test_apt_pins_scope_each_followed_origin() -> None:
    """policy.md: a ``Package: *`` pin below 500 for the site, and each package
    the origin was added for above 500. Else the probe reports ``unscoped:`` /
    ``unpinned:``, and the maintenance lane can replace an Ubuntu package."""
    records = _pin_records("\n\n".join(p.read_text() for p in (APT_PREFS, GH_PREFS)))
    for origin, packages in FOLLOWED.items():
        mine = [r for r in records if r["Pin"] == f"origin {origin}"]
        catch_all = [int(r["Pin-Priority"]) for r in mine if r["Package"] == "*"]
        assert catch_all and all(p < 500 for p in catch_all), origin
        named = [r for r in mine if r["Package"] != "*" and int(r["Pin-Priority"]) > 500]
        pinned = {p for r in named for p in r["Package"].split()}
        assert pinned == packages, origin


def test_apt_pins_installed_match_the_repo() -> None:
    if socket.gethostname() != HOST:
        pytest.skip("host state")
    if not APT_PREFS_INSTALLED.exists():
        pytest.skip(f"{APT_PREFS_INSTALLED} not installed yet (docs/DEPLOYMENT.md)")
    assert APT_PREFS_INSTALLED.read_text() == APT_PREFS.read_text()


def test_the_gh_source_is_signed_by_the_committed_key() -> None:
    """``Signed-By`` limits the key to this one origin. It has to name the path
    the key is installed at, or apt refuses the origin."""
    lines = [ln for ln in GH_SOURCE.read_text().splitlines() if ln and not ln.startswith("#")]
    assert dict(ln.split(": ", 1) for ln in lines) == {
        "Types": "deb",
        "URIs": "https://cli.github.com/packages",
        "Suites": "stable",
        "Components": "main",
        "Architectures": "amd64",
        "Signed-By": str(GH_INSTALLED[GH_KEY]),
    }


def test_the_gh_key_is_the_published_one() -> None:
    """The checksum cli/cli's docs/install_linux.md lists. If GitHub publishes a
    new key, check its fingerprints there before changing this."""
    assert hashlib.sha256(GH_KEY.read_bytes()).hexdigest() == (
        "cec6e9ed82d3949ca5f4428cc968b41ef5e7416cb3653cdfc2a421977663bbfd"
    )


def test_the_gh_origin_installed_matches_the_repo() -> None:
    """All three files or none: a source without its pins lets the origin
    replace Ubuntu packages, and pins without a source do nothing."""
    if socket.gethostname() != HOST:
        pytest.skip("host state")
    if not any(path.exists() for path in GH_INSTALLED.values()):
        pytest.skip("the gh origin is not installed yet (docs/PATCHING.md)")
    for ours, installed in GH_INSTALLED.items():
        assert installed.exists(), f"{installed} is missing"
        assert installed.read_bytes() == ours.read_bytes(), installed


# `/bin/sh -c` only as the release wrapper: any other inline script is one
# neither the restarter scan nor the test above reads.
WRAPPER = (
    '/bin/sh -c \'r=$$(pwd -P); export PYTHONPATH="$$r/src"; exec "$$r/.venv/bin/$$0" "$$@"\' '
)

# The skill's own form, without PYTHONPATH: its module imports nothing of ours, and
# tests/deploy/test_deploy_drift.py requires this ExecStart= word for word.
DRIFT_EXEC = '/bin/sh -c \'exec "$$(pwd -P)/.venv/bin/$$0" "$$@"\' python scripts/deploy_drift.py'


def test_every_unit_starts_through_the_wrapper_or_names_its_script() -> None:
    for unit in sorted(DEPLOY.glob("address-validator*.service")):
        if unit.name in MODULE_UNITS:
            continue
        for line in re.findall(r"^ExecStart(?:Pre|Post)?=(.*)$", unit.read_text(), re.M):
            command = line.lstrip("-@+!:")
            assert command == DRIFT_EXEC or command.startswith(
                (WRAPPER, "/bin/bash infra/", "/usr/bin/logger ")
            ), f"{unit.name}: {line}"
