"""Links, forms and Back load whole pages (#500).

Replacing ``<body>`` without a page load moves no focus, announces nothing and
leaves ``nav.js`` listening on a button that is gone, so the mobile menu dies.
Three things used to do it: ``hx-boost``, an ``hx-target="body"``, and htmx
restoring its history snapshot on Back.
"""

import json
import re
from html import unescape

import pytest
from starlette.testclient import TestClient

from tests.unit.routers.admin._admin_pages import admin_data, admin_urls

PAGES = [url for url in admin_urls() if "/_partials/" not in url]

# The routes that answer an HTMX filter with a fragment and everyone else with a page.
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


@pytest.mark.parametrize("url", PAGES)
def test_nothing_swaps_the_whole_body(client: TestClient, admin_headers: dict, url: str) -> None:
    html = client.get(url, headers=admin_headers).text
    assert "hx-boost" not in html
    assert 'hx-target="body"' not in html


def test_back_reloads_instead_of_restoring_a_snapshot(
    client: TestClient, admin_headers: dict
) -> None:
    """Size 0 also stops htmx saving pages, raw addresses included; theme.js clears old ones."""
    html = client.get("/admin/", headers=admin_headers).text
    match = re.search(r"""<meta name="htmx-config" content='([^']*)'>""", html)
    assert match, "no htmx-config meta tag"
    config = json.loads(unescape(match.group(1)))
    assert config == {
        "historyCacheSize": 0,
        "refreshOnHistoryMiss": True,
        # htmx's default is to wait for ever, and then nothing says it failed (#509)
        "timeout": 15000,
    }


@pytest.mark.parametrize("url", FILTERED)
@pytest.mark.parametrize("hx", [{}, {"HX-Request": "true"}])
def test_page_and_fragment_are_cached_apart(
    client: TestClient, admin_headers: dict, url: str, hx: dict
) -> None:
    """One URL, two bodies: without Vary, Back can show the cached fragment bare."""
    response = client.get(url, headers={**admin_headers, **hx})
    assert "HX-Request" in response.headers.get("vary", "")
    assert ("<body" in response.text) is (not hx)


def test_batches_filter_is_a_plain_form(client: TestClient, admin_headers: dict) -> None:
    html = client.get("/admin/batches/", headers=admin_headers).text
    assert re.search(r'<form method="get" action="/admin/batches/"', html)


@pytest.mark.parametrize("url", ["/admin/audit/", "/admin/candidates/"])
def test_clear_link_is_a_plain_link(client: TestClient, admin_headers: dict, url: str) -> None:
    html = client.get(url, headers=admin_headers).text
    clear = re.search(r"<a ([^>]*)>\s*Clear\s*</a>", html)
    assert clear, "no Clear link"
    assert f'href="{url}"' in clear.group(1)
    assert "hx-" not in clear.group(1)
