"""Address Validator — FastAPI application entry point."""

import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from address_validator.core.errors import APIError, api_error_response
from address_validator.core.logging import configure_logging
from address_validator.core.pipeline_version import load_custom_model
from address_validator.db import engine as db_engine
from address_validator.middleware.api_version import ApiVersionHeaderMiddleware
from address_validator.middleware.audit import AuditMiddleware
from address_validator.middleware.request_id import RequestIdMiddleware
from address_validator.models import ErrorResponse
from address_validator.routers.admin.router import admin_router, register_admin_exception_handlers
from address_validator.routers.v2 import countries as v2_countries
from address_validator.routers.v2 import health as v2_health
from address_validator.routers.v2 import parse as v2_parse
from address_validator.routers.v2 import standardize as v2_standardize
from address_validator.routers.v2 import validate as v2_validate
from address_validator.services.libpostal_client import LibpostalClient
from address_validator.services.validation.config import ValidationConfig, validate_config
from address_validator.services.validation.gcp_quota_sync import run_reconciliation_loop
from address_validator.services.validation.registry import ProviderRegistry

_THIS_DIR = Path(__file__).resolve().parent  # src/address_validator/

# Structured JSON logs on stdout, with request_id attached by the handler's
# RequestIdFilter. Under systemd, uvicorn is launched with
# `--log-config src/address_validator/core/log_config.json`, which configures
# the whole tree (including uvicorn's own loggers) before this module imports;
# this call then reinstalls an equivalent root handler and is the fallback for
# uvicorn invocations that omit --log-config.
configure_logging()

logger = logging.getLogger(__name__)


_DESCRIPTION = """
Parse, standardize, and validate physical addresses.

Uses geography-neutral field names (`region`, `postal_code`).
Supports **US** (USPS Publication 28 / USPS DPV / Google Address
Validation) and **Canada** (Canada Post / libpostal / Google Address
Validation).

All routes live under `/api/v2/`.  Pass `?component_profile=usps-pub28`
to return USPS Pub 28 component keys instead of the ISO 19160-4 default.
"""

_TAGS = [
    {
        "name": "v2",
        "description": "ISO 19160-4 component keys; US and CA addresses.",
    },
    {
        "name": "health",
        "description": "Service liveness probe. No authentication required.",
    },
]


async def _startup(app: FastAPI) -> asyncio.Task[None] | None:
    """Set API key, init DB, probe libpostal, validate config; return the quota-sync task."""
    app.state.api_key = os.environ.get("API_KEY", "").strip() or None
    load_custom_model()

    await db_engine.init_engine()
    try:
        app.state.engine = db_engine.get_engine()  # None when no DSN configured
    except RuntimeError:
        app.state.engine = None

    libpostal_url = os.getenv("LIBPOSTAL_URL", "http://localhost:4400")
    libpostal_client = LibpostalClient(base_url=libpostal_url)
    libpostal_reason = await libpostal_client.probe()
    if libpostal_reason is None:
        logger.info("libpostal sidecar reachable at %s", libpostal_url)
    else:
        logger.warning(
            "libpostal sidecar not reachable at %s (%s) — CA parsing will return 503",
            libpostal_url,
            libpostal_reason,
        )
    app.state.libpostal_client = libpostal_client

    config = validate_config()
    if config is None:
        config = ValidationConfig()
    registry = ProviderRegistry(config)

    # Eagerly construct provider singletons so quota sync wiring runs at boot.
    # Construction may make sync GCP network calls (Cloud Quotas / Monitoring),
    # so it runs in the default executor to keep them off the event loop (GH #177).
    await asyncio.get_running_loop().run_in_executor(None, registry.get_provider)
    app.state.registry = registry

    # Start reconciliation background task if Google provider is active
    reconciliation_task = None
    params = registry.get_reconciliation_params()
    if params:
        reconciliation_task = asyncio.create_task(
            run_reconciliation_loop(**params),
            name="google-quota-reconciliation",
        )
    return reconciliation_task


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """FastAPI lifespan context — run startup, and close providers and DB on shutdown."""
    try:
        reconciliation_task = await _startup(app)
    except Exception:
        # uvicorn logs a failed startup's traceback as the *message* of its own
        # record, with no exc_info, and the unit-failure tail sends only a
        # message's first line. This record is what names the class there (#252).
        logger.error("application startup failed", exc_info=True)
        raise

    yield

    # Cancel reconciliation task on shutdown
    if reconciliation_task is not None:
        reconciliation_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reconciliation_task

    await app.state.registry.close()
    await app.state.libpostal_client.aclose()
    await db_engine.close_engine()


app = FastAPI(
    lifespan=lifespan,
    title="Address Validator API",
    description=_DESCRIPTION,
    # Service version (semver). Bumped to 3.0.0 with the /api/v1 removal
    # (issue #117). The api_version field in response bodies tracks the
    # /api/v2/ route namespace and is independent of this service version.
    version="3.0.0",
    openapi_tags=_TAGS,
    contact={"name": "Cannabis Observer", "email": "greg@cannabis.observer"},
    license_info={"name": "Proprietary"},
)


def _parse_allowed_origins(value: str) -> list[str]:
    """Parse the ``ALLOWED_ORIGINS`` env var into a list of origins.

    Comma-separated origins, whitespace-tolerant. An empty/unset value yields
    ``[]`` — the restrictive default: CORSMiddleware then never emits an
    ``Access-Control-Allow-Origin`` grant, so browser cross-origin access is
    denied until origins are configured explicitly (GH #35). ``*`` is passed
    through for deployments that genuinely want any-origin access.
    """
    return [origin.strip() for origin in value.split(",") if origin.strip()]


app.add_middleware(
    CORSMiddleware,
    allow_origins=_parse_allowed_origins(os.environ.get("ALLOWED_ORIGINS", "")),
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)
# ── Middleware ordering is load-bearing ──────────────────────────────
# add_middleware is LIFO: last-registered wraps outermost, so it
# *executes first*.  Execution order (outermost → innermost):
#   ApiVersionHeaderMiddleware → RequestIdMiddleware → AuditMiddleware → CORS
# RequestIdMiddleware must execute BEFORE AuditMiddleware so that
# get_request_id() returns a value when the audit row is written.
# Do NOT reorder these lines.
# Regression tests: tests/unit/test_audit_middleware.py
app.add_middleware(AuditMiddleware)
app.add_middleware(RequestIdMiddleware)
app.add_middleware(ApiVersionHeaderMiddleware)


@app.exception_handler(APIError)
async def api_error_handler(_request: Request, exc: APIError) -> JSONResponse:
    """Serialise :class:`APIError` directly as the response body.

    Bypasses FastAPI's default ``HTTPException`` wrapping so the wire
    format is ``{"error": "...", "message": "..."}`` rather than
    ``{"detail": {...}}``.  The ``API-Version: 2`` response header is
    appended by :class:`ApiVersionHeaderMiddleware`.
    """
    return api_error_response(exc)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """Convert Pydantic request validation errors to the uniform :class:`ErrorResponse` shape.

    Pydantic raises :exc:`~fastapi.exceptions.RequestValidationError` for
    both field-level failures (e.g. ``max_length``) and model-level
    ``model_validator`` failures.  Without this handler FastAPI emits
    ``{"detail": [...]}``; this handler normalises all 422s to
    ``{"error": "validation_error", "message": "..."}``.

    For ``ValueError``-based validators the human message is extracted from
    the exception context (``ctx["error"]``) to avoid the redundant
    ``"Value error, "`` prefix Pydantic v2 prepends to ``msg``.

    The ``API-Version: 2`` response header is appended by
    :class:`ApiVersionHeaderMiddleware` for all ``/api/v2/`` paths.
    """
    messages: list[str] = []
    for err in exc.errors():
        ctx_error = err.get("ctx", {}).get("error")
        messages.append(str(ctx_error) if isinstance(ctx_error, Exception) else err["msg"])
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content=ErrorResponse(
            error="validation_error",
            message="; ".join(messages),
        ).model_dump(),
    )


# After the handlers above, never before: the admin error pages wrap them, and
# FastAPI keeps only the last handler registered for a class (#509).
register_admin_exception_handlers(app)

# v2 routes
app.include_router(v2_health.router)
app.include_router(v2_parse.router)
app.include_router(v2_standardize.router)
app.include_router(v2_validate.router)
app.include_router(v2_countries.router)

# Admin dashboard — excluded from public OpenAPI schema (exe.dev proxy auth, not X-API-Key)
app.include_router(admin_router, include_in_schema=False)
app.mount(
    "/static/admin",
    StaticFiles(directory=str(_THIS_DIR / "static" / "admin")),
    name="admin-static",
)
