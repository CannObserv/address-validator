"""A failed admin request shows a page in words; the API keeps its JSON (#509)."""

import re
from html import unescape
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.exc import IntegrityError
from starlette.testclient import TestClient

from address_validator.main import app
from address_validator.services.training_batches import InvalidTransitionError
from tests.unit.routers.admin._admin_pages import BATCH_SLUG, RAW_HASH, admin_data

ADMIN = "address_validator.routers.admin."
CANDIDATE = f"/admin/candidates/{RAW_HASH}"
TAKEN = IntegrityError("INSERT", {}, Exception("duplicate key"))


@pytest.fixture(autouse=True)
def _data(client: TestClient):
    with admin_data(client):
        yield


@pytest.fixture
def crashing(client: TestClient) -> TestClient:
    """A client that returns the 500 page instead of raising, on the same event loop."""
    c = TestClient(app, headers=dict(client.headers), raise_server_exceptions=False)
    c.portal = client.portal
    return c


def words(html: str) -> str:
    main = html[html.index("<main") : html.index("</main>")]
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", main))).strip()


def field(html: str, name: str) -> str:
    return re.search(rf'<input name="{name}"[^>]*>', html).group(0)


# --- the shared page ---


@pytest.mark.parametrize(
    ("url", "status", "says", "back"),
    [
        ("/admin/nope", 404, "There is no page at this address.", "/admin/"),
        ("/admin/endpoints/nope", 404, "There is no endpoint with that name.", "/admin/"),
        ("/admin/providers/nope", 404, "There is no provider with that name.", "/admin/"),
        ("/admin/audit/?status_min=50", 422, "Status min: Input should be", "/admin/audit/"),
        ("/admin/candidates/?page=0", 422, "Page: Input should be", "/admin/candidates/"),
    ],
)
def test_a_bad_address_gets_a_page(
    client: TestClient, admin_headers: dict, *, url: str, status: int, says: str, back: str
) -> None:
    response = client.get(url, headers=admin_headers)
    assert response.status_code == status
    assert says in words(response.text)
    assert f"Error {status}" in words(response.text)
    assert f'<a href="{back}"' in response.text[response.text.index("<main") :]


@pytest.mark.parametrize(
    ("query", "url", "says"),
    [
        ("candidates.get_candidate_group", CANDIDATE, "There is no candidate"),
        ("batches.get_batch_by_slug", "/admin/batches/gone", "There is no batch"),
    ],
)
def test_a_missing_item_gets_a_page(
    client: TestClient, admin_headers: dict, query: str, url: str, says: str
) -> None:
    with patch(ADMIN + query, AsyncMock(return_value=None)):
        response = client.get(url, headers=admin_headers)
    assert response.status_code == 404
    assert says in words(response.text)


def test_a_method_the_page_does_not_take_keeps_its_allow_header(
    client: TestClient, admin_headers: dict
) -> None:
    response = client.delete("/admin/audit/", headers=admin_headers)
    assert response.status_code == 405
    assert response.headers["allow"] == "GET"
    assert "didn't accept that request" in words(response.text)


# --- plain forms ---


def test_a_status_change_no_longer_allowed(client: TestClient, admin_headers: dict) -> None:
    with patch(ADMIN + "batches.transition_status", AsyncMock(side_effect=InvalidTransitionError)):
        response = client.post(
            f"/admin/batches/{BATCH_SLUG}/status", data={"status": "planned"}, headers=admin_headers
        )
    assert response.status_code == 400
    assert "This batch is active, so it can't move to planned." in words(response.text)
    assert f'<a href="/admin/batches/{BATCH_SLUG}"' in response.text


@pytest.mark.parametrize("form", [{}, {"batch_id": ""}])
def test_assign_with_no_batch_chosen(client: TestClient, admin_headers: dict, form: dict) -> None:
    response = client.post(f"{CANDIDATE}/batches", data=form, headers=admin_headers)
    assert response.status_code == 422
    assert "Choose a batch" in words(response.text)
    assert f'<a href="{CANDIDATE}"' in response.text


def test_assign_to_a_batch_that_is_gone(client: TestClient, admin_headers: dict) -> None:
    with patch(ADMIN + "candidates.assign_candidates", AsyncMock(side_effect=TAKEN)):
        response = client.post(
            f"{CANDIDATE}/batches", data={"batch_id": "x"}, headers=admin_headers
        )
    assert response.status_code == 409
    assert "That batch no longer exists. Nothing was assigned." in words(response.text)


def test_unassign_from_a_batch_that_is_gone(client: TestClient, admin_headers: dict) -> None:
    with patch(ADMIN + "candidates.get_batch_by_slug", AsyncMock(return_value=None)):
        response = client.post(f"{CANDIDATE}/batches/gone/unassign", headers=admin_headers)
    assert response.status_code == 409
    assert "That batch no longer exists. Nothing was removed." in words(response.text)
    assert f'<a href="{CANDIDATE}"' in response.text


# --- the create form comes back ---


@pytest.mark.parametrize("slug", ["", "   ", ".", "..", "a/b", "a\\b", "a?b", "a#b", "50%"])
def test_a_slug_whose_page_could_not_be_opened(
    client: TestClient, admin_headers: dict, slug: str
) -> None:
    create = AsyncMock()
    with patch(ADMIN + "batches.create_batch", create):
        response = client.post(
            "/admin/batches/",
            data={"slug": slug, "description": "kept", "targeted_failure_pattern": "also kept"},
            headers=admin_headers,
        )
    create.assert_not_awaited()
    assert response.status_code == 422
    html = unescape(response.text)
    assert "<details" in html
    assert re.search(r"<details[^>]* open>", html)
    assert f'value="{slug}"' in field(html, "slug")
    assert 'value="kept"' in field(html, "description")
    assert 'value="also kept"' in field(html, "targeted_failure_pattern")
    assert 'aria-invalid="true" aria-describedby="batch-slug-error" autofocus' in html
    assert re.search(r'<p id="batch-slug-error"[^>]*><strong>Error:</strong> \S', html)
    assert "aria-invalid" not in field(html, "description")
    assert "<title>Error: Training Batches" in html


def test_a_slug_already_taken(client: TestClient, admin_headers: dict) -> None:
    with patch(ADMIN + "batches.create_batch", AsyncMock(side_effect=TAKEN)):
        response = client.post(
            "/admin/batches/", data={"slug": "a", "description": "kept"}, headers=admin_headers
        )
    assert response.status_code == 409
    assert "There is already a batch called a." in words(response.text)
    assert 'value="kept"' in field(response.text, "description")


def test_every_wrong_field_is_named_and_the_first_takes_focus(
    client: TestClient, admin_headers: dict
) -> None:
    response = client.post("/admin/batches/", data={"description": " "}, headers=admin_headers)
    assert response.status_code == 422
    assert "autofocus" in field(response.text, "slug")
    description = field(response.text, "description")
    assert 'aria-describedby="batch-description-error"' in description
    assert "autofocus" not in description


def test_the_list_shows_no_errors_by_itself(client: TestClient, admin_headers: dict) -> None:
    html = client.get("/admin/batches/", headers=admin_headers).text
    assert '<details class="mb-6">' in html
    assert not re.search("aria-invalid|autofocus|Error:", html)


# --- a crash ---


@pytest.mark.parametrize(
    ("method", "url", "query", "unsure"),
    [
        ("GET", "/admin/batches/", "batches.list_batches", False),
        ("POST", f"{CANDIDATE}/batches", "candidates.assign_candidates", True),
    ],
)
def test_a_crash_gets_a_page(
    crashing: TestClient, admin_headers: dict, *, method: str, url: str, query: str, unsure: bool
) -> None:
    with patch(ADMIN + query, AsyncMock(side_effect=RuntimeError("secret detail"))):
        response = crashing.request(method, url, data={"batch_id": "x"}, headers=admin_headers)
    assert response.status_code == 500
    assert "unexpected problem" in words(response.text)
    assert ("may not have been saved" in words(response.text)) is unsure
    assert "secret detail" not in response.text


# --- everyone else is answered as before ---


def test_the_api_keeps_its_json(client: TestClient, admin_headers: dict) -> None:
    """Even from a browser signed in to the dashboard."""
    invalid = client.post("/api/v2/parse", json={}, headers=admin_headers)
    assert invalid.status_code == 422
    assert set(invalid.json()) == {"error", "message"}
    missing = client.get("/api/v2/nope", headers=admin_headers)
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Not Found"}
    assert client.get("/administrator", headers=admin_headers).json() == {"detail": "Not Found"}


def test_an_api_crash_is_answered_as_before(crashing: TestClient, admin_headers: dict) -> None:
    with patch("address_validator.routers.v2.health.HealthResponseV2", side_effect=RuntimeError):
        response = crashing.get("/api/v2/health", headers=admin_headers)
    assert response.status_code == 500
    assert response.text == "Internal Server Error"
    assert response.headers["content-type"].startswith("text/plain")


def test_someone_signed_out_gets_no_page(client: TestClient) -> None:
    response = client.get("/admin/nope")
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}
