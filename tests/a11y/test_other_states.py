"""The states ``render`` doesn't reach: nothing to list, a failure, the database down (#500).

``a11y_urls`` holds one set of data and accepts only 200 responses.
"""

import pytest
from starlette.testclient import TestClient

from tests.a11y.a11y_html import check_document, count_controls
from tests.unit.routers.admin._admin_pages import (
    BATCH_SLUG,
    RAW_HASH,
    admin_data,
    admin_urls,
)

EMPTY_TEXT = {
    "/admin/audit/": "No audit log entries found.",
    "/admin/batches/": "No batches.",
    f"/admin/batches/{BATCH_SLUG}": "No candidates assigned.",
    "/admin/candidates/": "No candidate groups found.",
    f"/admin/candidates/{RAW_HASH}": "not assigned to any batch",
}


@pytest.mark.parametrize("url", admin_urls())
def test_empty_pages_meet_the_rules(
    client: TestClient, admin_headers: dict[str, str], url: str
) -> None:
    with admin_data(client, empty=True):
        response = client.get(url, headers=admin_headers)
    assert response.status_code == 200
    assert EMPTY_TEXT.get(url, "") in response.text
    assert check_document(response.text) == []


@pytest.mark.parametrize(
    ("method", "url", "status"),
    [("GET", "/admin/nope", 404), ("POST", "/admin/batches/", 422)],
)
def test_the_failure_pages_meet_the_rules(
    client: TestClient, admin_headers: dict[str, str], method: str, url: str, status: int
) -> None:
    """The shared error page, and the create form with its errors (#509)."""
    with admin_data(client):
        response = client.request(method, url, headers=admin_headers)
    assert response.status_code == status
    assert check_document(response.text) == []


def test_the_503_page_meets_the_rules(client: TestClient, admin_headers: dict[str, str]) -> None:
    original = client.app.state.engine
    client.app.state.engine = None
    try:
        response = client.get("/admin/", headers=admin_headers)
    finally:
        client.app.state.engine = original
    assert response.status_code == 503
    assert count_controls(response.text) > 0
    assert check_document(response.text) == []
