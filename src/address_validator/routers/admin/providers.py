"""Per-provider detail view."""

import math
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from starlette.responses import Response

from address_validator.routers.admin._config import (
    HX_VARY,
    get_css_version,
    get_quota_info,
    templates,
)
from address_validator.routers.admin.deps import AdminContext, get_admin_context
from address_validator.routers.admin.queries import (
    get_audit_rows,
    get_provider_daily_usage,
    get_provider_stats,
)

router = APIRouter(prefix="/providers")

_VALID_PROVIDERS = {"usps", "google"}
_PER_PAGE = 50


@router.get("/{name}", response_class=HTMLResponse, response_model=None)
async def provider_detail(
    request: Request,
    name: str,
    *,
    page: int = Query(1, ge=1),
    client_ip: str | None = Query(None),
    status_code: Annotated[list[int] | None, Query()] = None,
    validation_status: Annotated[list[str] | None, Query()] = None,
    ctx: AdminContext = Depends(get_admin_context),
) -> Response:
    if name not in _VALID_PROVIDERS:
        raise HTTPException(status_code=404, detail="Unknown provider")

    stats = await get_provider_stats(ctx.engine, name)
    rows, total = await get_audit_rows(
        ctx.engine,
        page=page,
        per_page=_PER_PAGE,
        provider=name,
        client_ip=client_ip,
        status_codes=status_code,
        validation_statuses=validation_status,
    )

    total_pages = max(1, math.ceil(total / _PER_PAGE))
    filters = {
        "client_ip": client_ip,
        "status_codes": status_code or [],
        "validation_statuses": validation_status or [],
    }

    daily_usage = await get_provider_daily_usage(ctx.engine)
    quota = None
    for q in get_quota_info(ctx.request):
        if q["provider"] == name:
            quota = {**q, "requests_today": daily_usage.get(name, 0)}
            break

    # HTMX filter swap — table + pagination (#425). A tab open since before #500
    # can still send HX-Boosted, and gets the page.
    if request.headers.get("HX-Request") and not request.headers.get("HX-Boosted"):
        return templates.TemplateResponse(
            request,
            "admin/audit/_results.html",
            {
                "rows": rows,
                "page": page,
                "total_pages": total_pages,
                "show_result": True,
                "show_provider": False,
            },
            headers=HX_VARY,
        )

    return templates.TemplateResponse(
        request,
        "admin/providers/detail.html",
        {
            "user": ctx.user,
            "active_nav": f"provider_{name}",
            "css_version": get_css_version(),
            "provider_name": name,
            "stats": stats,
            "quota": quota,
            "rows": rows,
            "page": page,
            "total_pages": total_pages,
            "filters": filters,
            "show_result": True,
            "show_provider": False,
        },
        headers=HX_VARY,
    )
