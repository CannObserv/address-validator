"""Fixtures for the a11y guards copied from the ensuring-accessibility skill (#500).

The ``test_a11y_*.py`` files and ``a11y_html.py`` beside this one are copies:
never edit them, or ``check-copies.sh`` reports them as modified. What this repo
needs to differ goes here.
"""

from collections.abc import Callable, Iterator

import pytest
from starlette.testclient import TestClient

from tests.unit.routers.admin._admin_pages import admin_data, admin_urls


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
