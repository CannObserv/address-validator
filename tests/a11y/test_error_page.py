"""The database-down page: it answers 503, so ``a11y_urls`` can't hold it (#500)."""

from starlette.testclient import TestClient

from tests.a11y.a11y_html import check_document, count_controls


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
