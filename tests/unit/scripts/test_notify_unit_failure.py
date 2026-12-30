"""Tests for the unit-failure → notifier handler (GH #232).

No request reaches a real notifier: dispatch runs against a fake client, and the
one test that drives the real SDK points it at a closed local port.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace

import httpx2
import notify_unit_failure as nuf
import pytest
from notifier_client import AuthError

CONFIG_ENV = {
    "NOTIFIER_URL": "http://notifier.test:9000",
    "NOTIFIER_API_KEY": "nk_test",
    "NOTIFIER_UNIT_FAILURE_TEMPLATE_ID": "01TEMPLATE00000000000000000",
    "NOTIFIER_UNIT_FAILURE_CHANNEL_IDS": "01CHANNELA0000000000000000, 01CHANNELB0000000000000000",
}
MONITOR_ENV = {
    "MONITOR_SERVICE_RESULT": "exit-code",
    "MONITOR_EXIT_CODE": "exited",
    "MONITOR_EXIT_STATUS": "1",
    "MONITOR_INVOCATION_ID": "9fa5068adc894cab830dcd62dc49a77b",
}
UNIT = "address-validator-audit-archive.service"
DEPLOY = Path(nuf.__file__).parents[1] / "deploy"


class FakeClient:
    """Stands in for NotifierClient; records calls, returns canned responses."""

    def __init__(self, *, environment="production", status="succeeded", raises=None, **kwargs):
        self.init_kwargs = kwargs
        self.environment = environment
        self.status = status
        self.raises = raises
        self.dispatched: list[dict] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def health(self):
        if self.raises:
            raise self.raises
        return {"status": "ok", "environment": self.environment}

    async def dispatch(self, **kwargs):
        self.dispatched.append(kwargs)
        attempts = [SimpleNamespace(status="succeeded"), SimpleNamespace(status="failed")]
        if self.status == "succeeded":
            attempts = [SimpleNamespace(status="succeeded")] * 2
        return SimpleNamespace(id="01DISPATCH", status=self.status, attempts=attempts)


def _factory(**fake_kwargs):
    made: list[FakeClient] = []

    def factory(**kwargs):
        client = FakeClient(**fake_kwargs, **kwargs)
        made.append(client)
        return client

    return factory, made


# --- config -----------------------------------------------------------------


def test_load_config_unset_url_is_journal_only():
    assert nuf.load_config({}) is None
    assert nuf.load_config({"NOTIFIER_URL": "  ", "NOTIFIER_API_KEY": "nk_x"}) is None


def test_load_config_parses_channel_list():
    config = nuf.load_config(CONFIG_ENV)
    assert config is not None
    assert config.channel_ids == ["01CHANNELA0000000000000000", "01CHANNELB0000000000000000"]


def test_load_config_partial_names_what_is_missing():
    with pytest.raises(nuf.ConfigError, match="NOTIFIER_UNIT_FAILURE_CHANNEL_IDS"):
        nuf.load_config({**CONFIG_ENV, "NOTIFIER_UNIT_FAILURE_CHANNEL_IDS": " , "})


# --- failure + idempotency ----------------------------------------------------


def test_failure_from_monitor_env():
    failure = nuf.failure_from_env(UNIT, MONITOR_ENV)
    assert failure.summary == "exit-code (exited=1)"
    assert failure.idempotency_key == f"{UNIT}:9fa5068adc894cab830dcd62dc49a77b"


def test_manual_trigger_gets_a_fresh_key_each_time():
    """A replayed key returns the earlier dispatch and delivers nothing (notifier#95)."""
    failure = nuf.failure_from_env(UNIT, {})
    assert failure.summary == "manual"
    assert failure.idempotency_key == failure.idempotency_key  # stable once built
    other = nuf.failure_from_env(UNIT, {})
    assert failure.idempotency_key.startswith(f"{UNIT}:manual:")
    assert failure.idempotency_key != other.idempotency_key
    assert len(failure.idempotency_key) <= 200  # notifier's idempotency_key maxLength


# --- journal tail ------------------------------------------------------------


def _run_returning(stdout="", exc=None):
    calls: list[list[str]] = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        if exc:
            raise exc
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    return run, calls


def _entry(message, ident="uvicorn", pid="4242"):
    """One ``journalctl -o json`` line; 2026-10-19T16:00:00Z."""
    return json.dumps(
        {
            "__REALTIME_TIMESTAMP": "1792425600000000",
            "_HOSTNAME": "host",
            "SYSLOG_IDENTIFIER": ident,
            "_PID": pid,
            "MESSAGE": message,
        }
    )


def _journal(*messages):
    return "".join(_entry(m) + "\n" for m in messages)


PREFIX = "2026-10-19T16:00:00+00:00 host uvicorn[4242]: "
# Synthetic: the shape of a psycopg unique violation quoting a cache row.
SYNTHETIC_ADDRESS = "123 SYNTHETIC TEST AVE SPRINGFIELD ZZ 00000"
DETAIL = f"DETAIL:  Key (canonical_key)=({SYNTHETIC_ADDRESS}) already exists."
TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "/srv/app/db.py", line 12, in store\n'
    "    await conn.execute(stmt, {'raw': '" + SYNTHETIC_ADDRESS + "'})\n"
    "psycopg.errors.UniqueViolation: duplicate key value violates unique constraint\n" + DETAIL
)


def _app_record(**fields):
    record = {
        "level": "ERROR",
        "logger": "address_validator.main",
        "message": "application startup failed",
        "request_id": None,
        "timestamp": "2026-10-19T16:00:00+00:00",
    }
    return json.dumps(record | fields)


def _tail(*messages):
    run, _ = _run_returning(_journal(*messages))
    return nuf.journal_tail(nuf.failure_from_env(UNIT, MONITOR_ENV), run=run)


def test_journal_tail_scopes_to_invocation_at_warning():
    run, calls = _run_returning(_journal("line one", "", "line two"))
    tail = nuf.journal_tail(nuf.failure_from_env(UNIT, MONITOR_ENV), run=run)
    assert tail == f"{PREFIX}line one\n{PREFIX}line two"
    cmd = calls[0]
    assert cmd[cmd.index("-p") + 1] == "warning"
    assert cmd[cmd.index("-o") + 1] == "json"
    assert "--all" in cmd, "a message over 4 KiB would arrive as null"
    assert "_SYSTEMD_INVOCATION_ID=9fa5068adc894cab830dcd62dc49a77b" in cmd
    assert "-u" not in cmd


def test_journal_tail_manual_falls_back_to_unit():
    run, calls = _run_returning("")
    tail = nuf.journal_tail(nuf.failure_from_env(UNIT, {}), run=run)
    assert tail == "(no WARNING-or-higher lines for this run)"
    assert calls[0][-2:] == ["-u", UNIT]


def test_journal_tail_truncates_long_lines():
    tail = _tail("x" * 2000)
    assert len(tail) == nuf.TAIL_LINE_CHARS


def test_journal_tail_passes_timer_lines_through():
    """journal_logging's ``LEVEL: message`` and docker/Go text are unchanged."""
    lines = ["ERROR: archive upload failed (TimeoutError)", "docker: Error response from daemon"]
    assert _tail(*lines) == "\n".join(PREFIX + line for line in lines)


def test_journal_tail_json_record_sends_class_not_exception():
    """The PII guard: exc_info's frames and message never leave the host (#252)."""
    record = _app_record(exc_info=TRACEBACK, exc_type="psycopg.errors.UniqueViolation")
    tail = _tail(record)
    assert tail == (
        f"{PREFIX}ERROR address_validator.main: application startup failed"
        " [psycopg.errors.UniqueViolation]"
    )
    for leaked in (SYNTHETIC_ADDRESS, "DETAIL", "Traceback", "duplicate key", "db.py"):
        assert leaked not in tail


def test_journal_tail_json_record_drops_every_other_key():
    record = _app_record(
        level="WARNING", message="libpostal sidecar not reachable", raw=SYNTHETIC_ADDRESS
    )
    tail = _tail(record)
    assert tail == f"{PREFIX}WARNING address_validator.main: libpostal sidecar not reachable"


def test_journal_tail_json_record_keeps_only_the_message_first_line():
    """uvicorn logs a failed startup's traceback as the message itself."""
    tail = _tail(_app_record(logger="uvicorn.error", message=TRACEBACK))
    assert tail == f"{PREFIX}ERROR uvicorn.error: Traceback (most recent call last):"


def test_journal_tail_json_record_without_message_names_the_class():
    tail = _tail(_app_record(message="", exc_info=TRACEBACK, exc_type="ValueError"))
    assert tail == f"{PREFIX}ERROR address_validator.main: [ValueError]"


def test_journal_tail_parses_before_truncating():
    """A record far over the line limit still parses: truncate the rendering, not the JSON."""
    record = _app_record(exc_info=TRACEBACK * 50, exc_type="ValueError")
    assert len(record) > 10 * nuf.TAIL_LINE_CHARS
    assert _tail(record).endswith("application startup failed [ValueError]")


@pytest.mark.parametrize(
    "message",
    [
        _app_record(exc_info=TRACEBACK)[:300],  # journald LineMax split, or a broken writer
        json.dumps({"exc_info": TRACEBACK}),  # JSON, but no log record
        json.dumps(["not", "a", "record", SYNTHETIC_ADDRESS]),
    ],
)
def test_journal_tail_withholds_json_that_is_not_a_record(message):
    tail = _tail(message)
    assert tail == f"{PREFIX}(JSON record withheld: not a log record)"


def test_journal_tail_decodes_byte_list_messages():
    """``-o json`` gives a message with unprintable bytes as a list of ints."""
    entry = json.loads(_entry(""))
    entry["MESSAGE"] = list(b"ERROR: bad byte \x07 here")
    tail = nuf.journal_tail(
        nuf.failure_from_env(UNIT, MONITOR_ENV), run=_run_returning(json.dumps(entry))[0]
    )
    assert tail == f"{PREFIX}ERROR: bad byte \x07 here"


def test_journal_tail_survives_a_sparse_entry():
    run, _ = _run_returning(json.dumps({"MESSAGE": "ERROR: x"}) + "\nnot json\n")
    tail = nuf.journal_tail(nuf.failure_from_env(UNIT, MONITOR_ENV), run=run)
    assert tail == "? ? ?: ERROR: x"


@pytest.mark.parametrize(
    "exc", [FileNotFoundError("journalctl"), subprocess.TimeoutExpired("journalctl", 10)]
)
def test_journal_tail_unavailable_does_not_raise(exc):
    run, _ = _run_returning(exc=exc)
    tail = nuf.journal_tail(nuf.failure_from_env(UNIT, MONITOR_ENV), run=run)
    assert tail.startswith("(journal unavailable:")


# --- dispatch ----------------------------------------------------------------


async def test_notify_dispatches_template_with_variables():
    factory, made = _factory()
    config = nuf.load_config(CONFIG_ENV)
    failure = nuf.failure_from_env(UNIT, MONITOR_ENV)

    status = await nuf.notify(config, failure, "tail", host="av", client_factory=factory)

    assert status == "succeeded"
    (client,) = made
    assert client.init_kwargs["base_url"] == "http://notifier.test:9000"
    assert client.init_kwargs["api_key"] == "nk_test"
    (call,) = client.dispatched
    assert call["template_id"] == "01TEMPLATE00000000000000000"
    assert call["channel_ids"] == config.channel_ids
    assert call["variables"] == {
        "unit": UNIT,
        "result": "exit-code (exited=1)",
        "host": "av",
        "journal_tail": "tail",
    }
    assert call["idempotency_key"] == failure.idempotency_key
    assert call["metadata"]["event"] == "unit-failure"


@pytest.mark.parametrize("status", ["partial", "failed"])
async def test_notify_undelivered_status_is_a_warning(status, caplog):
    """202 does not mean delivered: the body's status decides (notifier#70)."""
    factory, _ = _factory(status=status)
    with caplog.at_level(logging.INFO, logger="notify_unit_failure"):
        result = await nuf.notify(
            nuf.load_config(CONFIG_ENV),
            nuf.failure_from_env(UNIT, MONITOR_ENV),
            "tail",
            host="av",
            client_factory=factory,
        )
    assert result == status
    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert "1 of 2 channels delivered" in record.getMessage()


async def test_notify_refuses_non_production_endpoint():
    factory, made = _factory(environment="development")
    result = await nuf.notify(
        nuf.load_config(CONFIG_ENV),
        nuf.failure_from_env(UNIT, MONITOR_ENV),
        "tail",
        host="av",
        client_factory=factory,
    )
    assert result is None
    assert made[0].dispatched == []


# --- main: always exit 0 ------------------------------------------------------


@pytest.fixture
def no_journal(monkeypatch):
    monkeypatch.setattr(nuf, "journal_tail", lambda failure: "tail")


def test_main_unset_config_is_journal_only(monkeypatch, caplog):
    def boom(**kwargs):
        raise AssertionError("no client when NOTIFIER_URL is unset")

    monkeypatch.setattr(nuf, "NotifierClient", boom)
    with caplog.at_level(logging.INFO, logger="notify_unit_failure"):
        assert nuf.main([UNIT], env=MONITOR_ENV) == 0
    assert "journal only" in caplog.text


def test_main_dispatches(monkeypatch, no_journal):
    factory, made = _factory()
    monkeypatch.setattr(nuf, "NotifierClient", factory)
    assert nuf.main([UNIT], env={**CONFIG_ENV, **MONITOR_ENV}) == 0
    assert len(made[0].dispatched) == 1


@pytest.mark.parametrize(
    ("exc", "unexpected"),
    [
        # httpx2's, not httpx's: notifier-client 0.4.0 re-raises httpx2's
        # exceptions, and a fake raising the old class would pass against the
        # old clause (#420).
        (httpx2.ConnectError("unreachable"), False),
        (AuthError("bad key", status_code=401), False),
        (RuntimeError("unexpected"), True),
    ],
    ids=["unreachable", "rejected", "unexpected"],
)
def test_main_fails_open(monkeypatch, no_journal, caplog, exc, unexpected):
    """Every failure fails open; only an unknown one is reported as unexpected."""
    factory, _ = _factory(raises=exc)
    monkeypatch.setattr(nuf, "NotifierClient", factory)
    with caplog.at_level(logging.WARNING, logger="notify_unit_failure"):
        assert nuf.main([UNIT], env={**CONFIG_ENV, **MONITOR_ENV}) == 0
    assert "the journal line stands" in caplog.text
    assert ("failed unexpectedly" in caplog.text) is unexpected


def test_main_stalled_notifier_is_bounded(monkeypatch, no_journal, caplog):
    """A stall inside the run budget becomes a caught TimeoutError, not a systemd kill."""

    class Stalling(FakeClient):
        async def health(self):
            await asyncio.sleep(5)

    monkeypatch.setattr(nuf, "RUN_BUDGET_SECONDS", 0.05)
    monkeypatch.setattr(nuf, "NotifierClient", Stalling)
    with caplog.at_level(logging.WARNING, logger="notify_unit_failure"):
        assert nuf.main([UNIT], env={**CONFIG_ENV, **MONITOR_ENV}) == 0
    assert "TimeoutError" in caplog.text


def test_run_budget_fits_inside_unit_timeout():
    """journalctl (10s) + the run budget must land before systemd's TimeoutStartSec=."""
    unit = (DEPLOY / "address-validator-unit-failure@.service").read_text()
    (line,) = [ln for ln in unit.splitlines() if ln.startswith("TimeoutStartSec=")]
    assert int(line.split("=")[1]) > 10 + nuf.RUN_BUDGET_SECONDS


def test_main_partial_config_fails_open(caplog):
    env = {"NOTIFIER_URL": "http://notifier.test:9000", **MONITOR_ENV}
    with caplog.at_level(logging.WARNING, logger="notify_unit_failure"):
        assert nuf.main([UNIT], env=env) == 0
    assert "ConfigError" in caplog.text


def test_main_bad_usage_still_exits_zero():
    assert nuf.main([], env={}) == 0


def test_main_real_sdk_unreachable_notifier_fails_open(no_journal, caplog):
    """The real client against a closed port: the SDK's own error type is caught."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {**CONFIG_ENV, **MONITOR_ENV, "NOTIFIER_URL": f"http://127.0.0.1:{port}"}
    with caplog.at_level(logging.WARNING, logger="notify_unit_failure"):
        assert nuf.main([UNIT], env=env) == 0
    assert "ConnectError" in caplog.text
    # The unexpected path's traceback names ConnectError too (#420).
    assert "failed unexpectedly" not in caplog.text
