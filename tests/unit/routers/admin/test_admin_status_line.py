"""One status line says what a swap did, and nothing else is read out (#509).

The swaps themselves aren't run here: this pins the markup they depend on, and
tests/js/status.test.js covers the failures. The announce guard runs both together, in
jsdom, but only in CI's gate job (docs/ACCESSIBILITY.md, #521).
"""

import re
from html import unescape
from unittest.mock import AsyncMock, patch

import pytest
from starlette.testclient import TestClient

from address_validator.routers.admin._config import results_sentence
from address_validator.routers.admin.candidates import _spoken
from tests.unit.routers.admin._admin_pages import RAW_ADDRESS, RAW_HASH, admin_data, admin_urls

CANDIDATES = "address_validator.routers.admin.candidates."
PAGES = [url for url in admin_urls() if "/_partials/" not in url]
FILTERED = [
    "/admin/audit/",
    "/admin/candidates/",
    "/admin/endpoints/parse",
    "/admin/providers/usps",
]


@pytest.fixture(autouse=True)
def _data(client: TestClient):
    with admin_data(client):
        yield


@pytest.fixture
def hx(admin_headers: dict) -> dict:
    return {**admin_headers, "HX-Request": "true"}


def announced(html: str) -> str:
    """Return the one sentence a response sends to the status line."""
    lines = re.findall(r'<p id="page-status" hx-swap-oob="innerHTML">(.*?)</p>', html, re.S)
    assert len(lines) == 1
    text = re.sub(r'<span aria-hidden="true">.*?</span>', "", lines[0])
    return unescape(re.sub(r"<[^>]+>", "", text)).strip()


@pytest.mark.parametrize("url", PAGES)
def test_the_status_line_is_the_only_live_region(
    client: TestClient, admin_headers: dict, url: str
) -> None:
    """In the page, empty, once, and after <main>, so no swap can replace it."""
    html = client.get(url, headers=admin_headers).text
    assert "aria-live" not in html
    assert re.findall(r'role="(status|alert|log)"', html) == ["status"]
    assert html.count('id="page-status"') == 1
    assert html.index('<p id="page-status" role="status"></p>') > html.index("</main>")
    assert "hx-swap-oob" not in html


@pytest.mark.parametrize("url", FILTERED)
def test_a_filter_says_the_count(client: TestClient, hx: dict, url: str) -> None:
    assert announced(client.get(url, headers=hx).text) == "120 results, page 1 of 3"


@pytest.mark.parametrize("url", FILTERED)
def test_a_filter_that_finds_nothing_says_so(client: TestClient, hx: dict, url: str) -> None:
    with admin_data(client, empty=True):
        assert announced(client.get(url, headers=hx).text) == "No results"


@pytest.mark.parametrize(
    ("args", "sentence"),
    [
        ((0, 1, 1), "No results"),
        ((1, 1, 1), "1 result"),
        ((12, 1, 1), "12 results"),
        ((1234, 2, 25), "1,234 results, page 2 of 25"),
    ],
)
def test_results_sentence(args: tuple[int, int, int], sentence: str) -> None:
    assert results_sentence(*args) == sentence


@pytest.mark.parametrize(
    ("status", "ends_up", "sentence"),
    [
        ("rejected", "rejected", f"Rejected {RAW_ADDRESS}"),
        ("new", "new", f"Reset {RAW_ADDRESS} to New"),
        ("new", "assigned", f"Reset {RAW_ADDRESS} to Assigned"),
    ],
)
def test_reject_and_reset_swap_only_the_label(
    client: TestClient, hx: dict, status: str, ends_up: str, sentence: str
) -> None:
    """The pressed button stays in the page, so it keeps keyboard focus (2.4.3)."""
    group = {"raw_address": RAW_ADDRESS, "raw_hash": RAW_HASH, "rollup_status": ends_up}
    with (
        patch(CANDIDATES + "update_candidate_status", AsyncMock()),
        patch(CANDIDATES + "get_candidate_group", AsyncMock(return_value=group)),
    ):
        html = client.post(
            f"/admin/candidates/{RAW_HASH}/status", data={"status": status}, headers=hx
        ).text
    assert announced(html) == sentence
    assert re.search(rf'^\s*<span id="status-{RAW_HASH}"', html)
    assert "<button" not in html


@pytest.mark.parametrize("url", ["/admin/candidates/", f"/admin/candidates/{RAW_HASH}"])
def test_reject_and_reset_target_a_label_without_buttons(
    client: TestClient, admin_headers: dict, url: str
) -> None:
    html = client.get(url, headers=admin_headers).text
    targets = set(re.findall(r'hx-target="#(status-[^"]+)"', html))
    assert targets
    for target in targets:
        label = re.search(rf'<span id="{target}".*?</span>\s*</span>', html, re.S)
        assert label, f"{target} is not a label"
        assert "<button" not in label.group(0)


def test_reject_and_reset_wait_for_each_other(client: TestClient, admin_headers: dict) -> None:
    """Side by side, the row could end up showing the first press's status."""
    html = client.get("/admin/candidates/", headers=admin_headers).text
    pairs = re.findall(r'<div [^>]*hx-sync="this:queue last">(.*?)</div>', html, re.S)
    assert len(pairs) == 4
    assert all(p.count("<button") == 2 for p in pairs)


@pytest.mark.parametrize(("notes", "verb"), [("by hand", "Saved"), (None, "Cleared")])
def test_save_swaps_nothing(client: TestClient, hx: dict, notes: str | None, verb: str) -> None:
    """Replacing the form drops focus and whatever was typed since Save was pressed."""
    page = client.get(f"/admin/candidates/{RAW_HASH}", headers=hx).text
    form = re.search(r'<form hx-post="[^"]*/notes"([^>]*)>', page)
    assert form
    assert 'hx-swap="none"' in form.group(1)

    group = {"raw_address": RAW_ADDRESS, "raw_hash": RAW_HASH, "notes": notes}
    with (
        patch(CANDIDATES + "update_candidate_notes", AsyncMock()),
        patch(CANDIDATES + "get_candidate_group", AsyncMock(return_value=group)),
    ):
        html = client.post(
            f"/admin/candidates/{RAW_HASH}/notes", data={"notes": notes or ""}, headers=hx
        ).text
    assert announced(html) == f"{verb} the note for {RAW_ADDRESS}"
    assert "<form" not in html


def test_a_very_long_address_is_shortened() -> None:
    """Whole, it could fill a phone's screen. The row still shows all of it."""
    assert _spoken("a" * 100) == "a" * 100
    assert _spoken("a" * 1000) == "a" * 99 + "…"


def test_the_address_is_escaped(client: TestClient, hx: dict) -> None:
    group = {"raw_address": "<b>1 & 2</b>", "raw_hash": RAW_HASH, "rollup_status": "rejected"}
    with (
        patch(CANDIDATES + "update_candidate_status", AsyncMock()),
        patch(CANDIDATES + "get_candidate_group", AsyncMock(return_value=group)),
    ):
        html = client.post(
            f"/admin/candidates/{RAW_HASH}/status", data={"status": "rejected"}, headers=hx
        ).text
    assert "Rejected &lt;b&gt;1 &amp; 2&lt;/b&gt;" in html


def test_an_expired_login_never_swaps_in_the_login_page(client: TestClient) -> None:
    """htmx follows a redirect, so it gets a 401 instead. A page still redirects."""
    url = f"/admin/candidates/{RAW_HASH}/status"
    swap = client.post(url, headers={"HX-Request": "true"}, follow_redirects=False)
    assert swap.status_code == 401
    assert "location" not in swap.headers
    page = client.post(url, follow_redirects=False)
    assert page.status_code == 302
