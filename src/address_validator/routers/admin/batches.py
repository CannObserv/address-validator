"""Admin batch views — list, detail, plan-new, transition status."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.exc import IntegrityError

if TYPE_CHECKING:
    from starlette.responses import Response

from address_validator.routers.admin._config import get_css_version, templates
from address_validator.routers.admin.deps import AdminContext, get_admin_context
from address_validator.routers.admin.queries import (
    get_batch_by_slug,
    get_batch_candidates,
    list_batches,
)
from address_validator.services.training_batches import (
    InvalidTransitionError,
    create_batch,
    slug_problem,
    transition_status,
)

router = APIRouter(prefix="/batches")

_VALID_STATUSES: frozenset[str] = frozenset(
    {"planned", "active", "deployed", "observing", "closed"}
)


async def _list_page(
    request: Request,
    ctx: AdminContext,
    *,
    filter_status: str | None = None,
    form: dict[str, str] | None = None,
    errors: dict[str, str] | None = None,
    status_code: int = 200,
) -> Response:
    """Render the list. *form* and *errors* bring back a create form that failed."""
    rows = await list_batches(ctx.engine, status=filter_status)
    return templates.TemplateResponse(
        request,
        "admin/batches/index.html",
        {
            "user": ctx.user,
            "active_nav": "batches",
            "css_version": get_css_version(),
            "rows": rows,
            "filter_status": filter_status,
            "form": form or {},
            "errors": errors or {},
        },
        status_code=status_code,
    )


@router.get("/", response_class=HTMLResponse, response_model=None)
async def batches_list(
    request: Request,
    status: str | None = Query(None),
    ctx: AdminContext = Depends(get_admin_context),
) -> Response:
    filter_status = status if status in _VALID_STATUSES else None
    return await _list_page(request, ctx, filter_status=filter_status)


@router.post("/", response_class=HTMLResponse, response_model=None)
async def batches_create(
    request: Request,
    # Not required here: FastAPI would answer before the form could come back (#509).
    slug: str = Form(""),
    description: str = Form(""),
    targeted_failure_pattern: str = Form(""),
    ctx: AdminContext = Depends(get_admin_context),
) -> Response:
    form = {
        "slug": slug,
        "description": description,
        "targeted_failure_pattern": targeted_failure_pattern,
    }
    clean_slug = slug.strip()
    errors: dict[str, str] = {}
    if problem := slug_problem(clean_slug):
        errors["slug"] = problem
    if not description.strip():
        errors["description"] = "Enter a description."
    if errors:
        return await _list_page(request, ctx, form=form, errors=errors, status_code=422)
    try:
        await create_batch(
            ctx.engine,
            slug=clean_slug,
            description=description.strip(),
            targeted_failure_pattern=targeted_failure_pattern.strip() or None,
        )
    except IntegrityError:
        errors["slug"] = f"There is already a batch called {clean_slug}. Choose another slug."
        return await _list_page(request, ctx, form=form, errors=errors, status_code=409)
    return RedirectResponse(url=f"/admin/batches/{clean_slug}", status_code=303)


@router.get("/{slug}", response_class=HTMLResponse, response_model=None)
async def batches_detail(
    request: Request,
    slug: str,
    ctx: AdminContext = Depends(get_admin_context),
) -> Response:
    batch = await get_batch_by_slug(ctx.engine, slug=slug)
    if batch is None:
        raise HTTPException(status_code=404, detail="There is no batch with that name.")
    candidates = await get_batch_candidates(ctx.engine, batch_id=batch["id"])
    return templates.TemplateResponse(
        request,
        "admin/batches/detail.html",
        {
            "user": ctx.user,
            "active_nav": "batches",
            "css_version": get_css_version(),
            "batch": batch,
            "candidates": candidates,
        },
    )


@router.post("/{slug}/status", response_class=HTMLResponse, response_model=None)
async def batches_transition(
    request: Request,
    slug: str,
    status: str = Form(...),
    ctx: AdminContext = Depends(get_admin_context),
) -> Response:
    batch = await get_batch_by_slug(ctx.engine, slug=slug)
    if batch is None:
        raise HTTPException(status_code=404, detail="There is no batch with that name.")
    try:
        await transition_status(ctx.engine, batch_id=batch["id"], target=status)
    except InvalidTransitionError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"This batch is {batch['status']}, so it can't move to {status}."
            " Nothing was changed.",
        ) from exc
    return RedirectResponse(url=f"/admin/batches/{slug}", status_code=303)
