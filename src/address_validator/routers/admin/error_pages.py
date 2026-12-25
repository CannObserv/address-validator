"""The page an admin sees when a request fails (#509).

Without this a failed form shows raw JSON. FastAPI keeps one handler per exception
class for the whole app, so each handler here answers only for ``/admin`` requests
from a signed-in user and passes the rest to the handler that was there before.
"""

from collections.abc import Awaitable, Callable
from http import HTTPStatus
from urllib.parse import quote

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse
from starlette.exceptions import HTTPException

from address_validator.routers.admin._config import get_css_version, templates
from address_validator.routers.admin.deps import AdminAuthRequired, AdminUser, get_admin_user

_Handler = Callable[[Request, Exception], Awaitable[Response]]

_HEADINGS = {404: "Not found", 422: "Check what you entered", 500: "Something went wrong"}

# Sections with a list page to go back to. The others go to the dashboard.
_LISTS = {"audit": "the audit log", "batches": "batches", "candidates": "candidates"}


def _signed_in_admin(request: Request) -> AdminUser | None:
    path = request.url.path
    if path != "/admin" and not path.startswith("/admin/"):
        return None
    try:
        return get_admin_user(request)
    except AdminAuthRequired:
        return None


def _way_back(request: Request, status_code: int) -> tuple[str, str]:
    """Return the link off the error page: the item acted on, its list, or the dashboard."""
    _, section, *rest = [*request.scope["path"].strip("/").split("/"), ""]
    if section not in _LISTS:
        return "/admin/", "the dashboard"
    item = rest[0] if rest else ""
    if request.method == "POST" and item and status_code != HTTPStatus.NOT_FOUND:
        return f"/admin/{section}/{quote(item, safe='')}", "the page you were on"
    return f"/admin/{section}/", _LISTS[section]


def _error_page(
    request: Request,
    user: AdminUser,
    status_code: int,
    messages: list[str],
    headers: dict[str, str] | None = None,
) -> Response:
    back_url, back_label = _way_back(request, status_code)
    return templates.TemplateResponse(
        request,
        "admin/error.html",
        {
            "user": user,
            "active_nav": "",
            "css_version": get_css_version(),
            "status_code": status_code,
            "heading": _HEADINGS.get(status_code, "That didn't work"),
            "messages": messages,
            "back_url": back_url,
            "back_label": back_label,
        },
        status_code=status_code,
        headers=headers,
    )


def _http_messages(exc: HTTPException) -> list[str]:
    """The view's own sentence, or one for the bare phrase Starlette sends ("Not Found")."""
    if exc.detail != HTTPStatus(exc.status_code).phrase:
        return [str(exc.detail)]
    if exc.status_code == HTTPStatus.NOT_FOUND:
        return ["There is no page at this address."]
    return ["The server didn't accept that request."]


def _validation_messages(exc: RequestValidationError) -> list[str]:
    """One sentence per field. The value sent is left out."""
    return [
        f"{str(err['loc'][-1]).replace('_', ' ').capitalize()}: {err['msg']}."
        for err in exc.errors()
    ]


async def _plain_500(_request: Request, _exc: Exception) -> Response:
    """Starlette's own answer to an unhandled exception."""
    return PlainTextResponse("Internal Server Error", status_code=500)


def register_error_pages(app: FastAPI) -> None:
    """Register the handlers. Call it after the app's own: the last one registered wins."""
    other_http: _Handler = app.exception_handlers[HTTPException]
    other_validation: _Handler = app.exception_handlers[RequestValidationError]
    other_crash: _Handler = app.exception_handlers.get(Exception, _plain_500)

    async def http_error(request: Request, exc: HTTPException) -> Response:
        user = _signed_in_admin(request)
        if user is None:
            return await other_http(request, exc)
        return _error_page(request, user, exc.status_code, _http_messages(exc), headers=exc.headers)

    async def validation_error(request: Request, exc: RequestValidationError) -> Response:
        user = _signed_in_admin(request)
        if user is None:
            return await other_validation(request, exc)
        return _error_page(request, user, 422, _validation_messages(exc))

    async def crash(request: Request, exc: Exception) -> Response:
        # Starlette re-raises after this, so the traceback is still logged.
        user = _signed_in_admin(request)
        if user is None:
            return await other_crash(request, exc)
        messages = ["The server hit an unexpected problem."]
        if request.method == "POST":
            messages.append("The change may not have been saved.")
        return _error_page(request, user, 500, messages)

    app.add_exception_handler(HTTPException, http_error)
    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_exception_handler(Exception, crash)
