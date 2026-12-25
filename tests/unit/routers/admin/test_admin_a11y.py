"""Accessibility rules the copied guards in ``tests/a11y/`` don't check (#500).

The rules are in docs/ACCESSIBILITY.md; the names below are the ones its tables
cite. Everything runs over rendered pages, so an included partial counts.
"""

import re
from html import unescape
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from address_validator.routers import admin
from address_validator.routers.admin._config import VS_META
from tests.unit.routers.admin._admin_pages import (
    BATCH_SLUG,
    RAW_ADDRESS,
    RAW_HASH,
    admin_data,
    admin_urls,
)

PAGES = [url for url in admin_urls() if "/_partials/" not in url]

# A page that is not in the nav itself -> the nav link it belongs to.
NAV_LINK = {
    f"/admin/candidates/{RAW_HASH}": "/admin/candidates/",
    f"/admin/batches/{BATCH_SLUG}": "/admin/batches/",
}


@pytest.fixture(autouse=True)
def _data(client: TestClient):
    with admin_data(client):
        yield


def _get(client: TestClient, headers: dict, url: str) -> str:
    response = client.get(url, headers=headers)
    assert response.status_code == 200
    return unescape(response.text)


def test_every_column_header_has_a_scope(client: TestClient, admin_headers: dict) -> None:
    headers = [
        th for url in PAGES for th in re.findall(r"<th\b[^>]*>", _get(client, admin_headers, url))
    ]
    assert len(headers) >= 29
    assert [th for th in headers if 'scope="col"' not in th] == []


@pytest.mark.parametrize("url", PAGES)
def test_nav_marks_the_current_page(client: TestClient, admin_headers: dict, url: str) -> None:
    """Once in the mobile menu, once in the sidebar, both naming the same page."""
    html = _get(client, admin_headers, url)
    current = re.findall(r'<a href="([^"]*)"[^>]*aria-current="page"', html)
    assert len(current) == 2
    assert set(current) == {NAV_LINK.get(url, url)}


def test_row_actions_name_their_row(client: TestClient, admin_headers: dict) -> None:
    html = _get(client, admin_headers, "/admin/candidates/")
    for action in ("Reject", "Reset"):
        names = re.findall(rf'aria-label="({action} [^"]*)"', html)
        assert len(names) == 4
        assert len(set(names)) == 4, "two rows share a button name"
        assert f"{action} {RAW_ADDRESS}" in names


def test_remove_button_names_its_batch(client: TestClient, admin_headers: dict) -> None:
    html = _get(client, admin_headers, f"/admin/candidates/{RAW_HASH}")
    assert f'aria-label="Remove from batch {BATCH_SLUG}"' in html


@pytest.mark.parametrize(
    ("url", "names"),
    [("/admin/endpoints/parse", ["Status:"]), ("/admin/providers/usps", ["Status:", "Result:"])],
)
def test_filter_chips_are_named_groups(
    client: TestClient, admin_headers: dict, url: str, names: list[str]
) -> None:
    html = _get(client, admin_headers, url)
    ids = re.findall(r'role="group" aria-labelledby="([^"]+)"', html)
    found = [re.search(rf'id="{i}"[^>]*>([^<]+)<', html).group(1) for i in ids]
    assert found == names


@pytest.mark.parametrize("url", ["/admin/endpoints/parse", "/admin/providers/usps"])
def test_filter_chips_show_keyboard_focus(
    client: TestClient, admin_headers: dict, url: str
) -> None:
    """The checkbox itself is sr-only, so its chip has to show the focus."""
    html = _get(client, admin_headers, url)
    chips = re.findall(r'class="sr-only peer">\s*<span class="([^"]*)"', html)
    assert len(chips) >= 4
    assert [c for c in chips if "peer-focus-visible:outline-2" not in c] == []


@pytest.mark.parametrize("url", ["/admin/audit/", "/admin/candidates/"])
def test_long_text_is_never_cut_off(client: TestClient, admin_headers: dict, url: str) -> None:
    """A title tooltip was the only way to read the rest, and only with a mouse."""
    html = _get(client, admin_headers, url)
    assert re.search(rf">\s*{re.escape(RAW_ADDRESS)}\s*</(?:a|span)>", html)
    if url == "/admin/candidates/":
        assert re.search(r">\s*checked by hand\s*</span>", html)
    assert not re.search(r"truncate|line-clamp|text-ellipsis", html)


def test_validation_result_is_shown_in_words(client: TestClient, admin_headers: dict) -> None:
    """Two results share the ▲ symbol, so the symbol alone can't tell them apart."""
    html = _get(client, admin_headers, "/admin/providers/usps")
    table = html[html.index('id="audit-rows"') :]
    for label in ("Missing Secondary", "Bad Secondary"):
        assert re.search(rf"<span>{label}</span>", table)


@pytest.mark.parametrize("status", sorted(VS_META))
def test_validation_result_uses_its_own_colour(
    client: TestClient, admin_headers: dict, status: str
) -> None:
    """Not Found and Undetermined are not errors, so the table must not show them red."""
    meta = VS_META[status]
    html = _get(client, admin_headers, "/admin/providers/usps")
    table = html[html.index('id="audit-rows"') :]
    before = table[: table.index(f"<span>{meta['label']}</span>")]
    classes = re.findall(r'class="(inline-flex[^"]*)"', before)[-1]
    assert f"text-{meta['color']}-" in classes


def test_field_borders_stand_out(client: TestClient, admin_headers: dict) -> None:
    """WCAG 1.4.11: gray-500 is 3:1 on both themes' cards; gray-300 and -600 aren't."""
    fields = [
        tag
        for url in PAGES
        for tag in re.findall(
            r"<(?:input|select|textarea)\b[^>]*>", _get(client, admin_headers, url)
        )
        if 'type="checkbox"' not in tag and 'type="hidden"' not in tag
    ]
    assert len(fields) >= 17
    assert [f for f in fields if "border-gray-500" not in f] == []


def test_no_admin_route_hides_from_the_sweep() -> None:
    """admin_urls() reads the schema, so a route left out of it is never checked."""
    package = Path(admin.__file__).parent
    hidden = [p.name for p in package.rglob("*.py") if "include_in_schema" in p.read_text()]
    assert hidden == []
