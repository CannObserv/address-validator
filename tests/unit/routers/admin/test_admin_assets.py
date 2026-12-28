"""The admin pages run only what this app serves (#521).

A script or stylesheet from another site runs whatever that site sends, and stops
the dashboard when that site is down.
"""

import hashlib
import re
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

import address_validator
from tests.unit.routers.admin._admin_pages import admin_data, admin_urls

STATIC = Path(address_validator.__file__).parent / "static" / "admin"
VENDOR = STATIC / "vendor"
# Each file as its release publishes it: npm's htmx.org-1.9.12.tgz, dist/htmx.min.js.
SHA256 = {
    "htmx-1.9.12.min.js": "449317ade7881e949510db614991e195c3a099c4c791c24dacec55f9f4a2a452",
}
PAGES = [url for url in admin_urls() if "/_partials/" not in url]


class _Assets(HTMLParser):
    """Collect what a page makes the browser load and run, or apply."""

    def __init__(self) -> None:
        super().__init__()
        self.scripts: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = dict(attrs)
        if tag == "script" and found.get("src"):
            self.scripts.append(found["src"])
        # An icon only shows a picture; every other rel loads something, or prepares to.
        rel = set((found.get("rel") or "").lower().split())
        if tag == "link" and "icon" not in rel:
            self.links.append(found.get("href") or "")


def _check(client: TestClient, html: str) -> None:
    page = _Assets()
    page.feed(html)
    assert page.scripts
    assert page.links
    for url in [*page.scripts, *page.links]:
        assert url.startswith("/static/admin/"), f"{url} isn't served from here"
        assert client.get(url).status_code == 200, f"{url} is missing"


@pytest.mark.parametrize("url", PAGES)
def test_a_page_loads_nothing_from_another_site(
    client: TestClient, admin_headers: dict, url: str
) -> None:
    with admin_data(client):
        html = client.get(url, headers=admin_headers).text
    _check(client, html)


def test_an_error_page_loads_nothing_from_another_site(
    client: TestClient, admin_headers: dict
) -> None:
    with admin_data(client):
        response = client.get("/admin/nope", headers=admin_headers)
    assert response.status_code == 404
    _check(client, response.text)


def test_our_own_files_import_nothing_from_another_site() -> None:
    files = [*STATIC.glob("js/*.js"), STATIC / "css" / "tailwind.css"]
    assert len(files) > 1
    outside = re.compile(
        r"""@import|url\(\s*['"]?(?:https?:)?//|(?:from|import)\s*\(?\s*['"](?:https?:)?//"""
    )
    assert not [f.name for f in files if outside.search(f.read_text(encoding="utf-8"))]


def test_the_503_page_loads_nothing_from_another_site(
    client: TestClient, admin_headers: dict
) -> None:
    with patch.object(client.app.state, "engine", None):
        response = client.get("/admin/", headers=admin_headers)
    assert response.status_code == 503
    _check(client, response.text)


def test_vendored_files_are_the_published_ones() -> None:
    """Never edit one. To upgrade, add the new file under its own name (#530)."""
    served = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in VENDOR.iterdir()}
    assert served == SHA256


def test_every_page_runs_the_vendored_htmx(client: TestClient, admin_headers: dict) -> None:
    """Deferred, so it runs before the modules that listen for its events. The name holds
    the version, so an upgrade never meets an old cached copy."""
    with admin_data(client):
        html = client.get("/admin/", headers=admin_headers).text
    tags = re.findall(r"<script [^>]*htmx[^>]*>", html)
    assert tags == ['<script src="/static/admin/vendor/htmx-1.9.12.min.js" defer>']
