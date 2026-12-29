"""Fixtures for the a11y guards copied from the ensuring-accessibility skill (#500).

The ``test_a11y_*.py`` files, ``a11y_html.py`` and ``a11y-announce.mjs`` beside
this one are copies: never edit them, or ``check-copies.sh`` reports them
as modified. What this repo needs to differ goes here.
"""

import re
import threading
import time
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import uvicorn
from starlette.testclient import TestClient

from address_validator.main import app
from tests.unit.routers.admin._admin_pages import (
    RAW_ADDRESS,
    RAW_HASH,
    admin_data,
    admin_urls,
)

CANDIDATES = "address_validator.routers.admin.candidates."
CANDIDATE = f"/admin/candidates/{RAW_HASH}"


@pytest.fixture
def a11y_template_paths() -> list[str]:
    return ["src/address_validator/templates/"]


@pytest.fixture
def a11y_static_allow() -> dict[str, str]:
    """Findings to accept, each with a reason. Kept empty: fix the template."""
    return {}


@pytest.fixture
def a11y_urls() -> list[str]:
    """Every admin page, read from the router, plus a page 2 for its Prev link."""
    return [*admin_urls(), "/admin/audit/?page=2"]


@pytest.fixture
def a11y_request(
    client: TestClient, admin_headers: dict[str, str]
) -> Iterator[Callable[[str], tuple[int, str]]]:
    def get(path: str) -> tuple[int, str]:
        response = client.get(path, headers=admin_headers, follow_redirects=False)
        return response.status_code, response.text

    with admin_data(client):
        yield get


@pytest.fixture
def a11y_min_controls() -> int:
    """The first green run's count. Lower it only when a control really goes."""
    return 123


# --- announce (#521): runs only when A11Y_TIERS names it ----------------------


def _failed(unsure: str) -> re.Pattern[str]:
    """Match what status.js says after a 500 and after a dropped connection.

    The guard takes one pattern for both, so it can't tell a swapped reason:
    ``tests/js/status.test.js`` checks which failure gets which.
    """
    why = r"(The server had a problem \(error 500\)|Couldn't reach the server)"
    return re.compile(rf"Failed: {why}\. {re.escape(unsure)}")


def _filter(name: str, url: str) -> dict:
    return {
        "name": f"{name}: Filter",
        "url": url,
        "press": "main form[hx-get] button[type=submit]",
        "says": "120 results, page 1 of 3",
        "request": f"{url}?*",
        "fails": _failed("The list hasn't changed."),
    }


def _action(name: str, url: str, press: str, says: str, posts_to: str) -> dict:
    return {
        "name": name,
        "url": url,
        "press": press,
        "says": says,
        "request": f"{CANDIDATE}/{posts_to}",
        "fails": _failed("The change may not have been saved."),
    }


@pytest.fixture
def a11y_interactions() -> dict[str, list[dict]]:
    """Every swap a person starts. None has a ``focus``, so it must stay on the control."""
    reject, reset = (f'role=button[name="{verb} {RAW_ADDRESS}"]' for verb in ("Reject", "Reset"))
    rejected, was_reset = f"Rejected {RAW_ADDRESS}", f"Reset {RAW_ADDRESS} to New"
    saved = f"Saved the note for {RAW_ADDRESS}"
    return {
        "swaps": [
            _filter("audit list", "/admin/audit/"),
            _filter("candidates list", "/admin/candidates/"),
            _filter("provider detail", "/admin/providers/usps"),
            _filter("endpoint detail", "/admin/endpoints/parse"),
            # One template draws both buttons on both pages, so each page tries one.
            _action("candidates list: Reject", "/admin/candidates/", reject, rejected, "status"),
            _action("candidate detail: Reset", CANDIDATE, reset, was_reset, "status"),
            _action(
                "candidate detail: Save", CANDIDATE, 'role=button[name="Save"]', saved, "notes"
            ),
        ]
    }


@pytest.fixture
def a11y_announce_headers(admin_headers: dict[str, str]) -> dict[str, str]:
    return admin_headers


@pytest.fixture
def a11y_base_url() -> Iterator[str]:
    """Serve the app from this process, where ``admin_data`` patches its queries.

    ``lifespan="off"``: the app's startup needs Postgres, which CI's gate job hasn't.
    """
    server = uvicorn.Server(uvicorn.Config(app, port=0, lifespan="off", log_config=None))
    thread = threading.Thread(target=server.run, daemon=True)
    with (
        admin_data(SimpleNamespace(app=app)),
        patch(CANDIDATES + "update_candidate_status", AsyncMock()),
        patch(CANDIDATES + "update_candidate_notes", AsyncMock()),
    ):
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                assert thread.is_alive(), "the server stopped while starting"
                assert time.monotonic() < deadline, "the server didn't start in 10 s"
                time.sleep(0.05)
            yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join(10)
