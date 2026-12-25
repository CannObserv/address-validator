"""Every admin page, rendered with data and no database (#500).

Shared by the unit tests here and the a11y render tier (``tests/a11y/``). The
mocked rows cover every status and control. ``empty=True`` renders the same pages
with nothing to list, for the "none found" text.
"""

import re
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from starlette.testclient import TestClient

from address_validator.core.validation_status import VALIDATION_STATUSES
from address_validator.routers.admin.router import admin_router

_ADMIN = "address_validator.routers.admin."
_NOW = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)

RAW_HASH = "a" * 64
RAW_ADDRESS = "123 MAIN ST STE 1, SMP - 2 SEATTLE WA 98101"
BATCH_SLUG = "multi-unit"

# Path parameter -> the values that reach every page behind it. A new parameter
# with no entry fails in admin_urls() rather than being skipped.
_PARAMS = {
    "/admin/endpoints/{name}": ["parse", "standardize", "validate"],
    "/admin/providers/{name}": ["usps", "google"],
    "/admin/candidates/{raw_hash}": [RAW_HASH],
    "/admin/batches/{slug}": [BATCH_SLUG],
}


def admin_urls() -> list[str]:
    """Return every admin GET URL, enumerated from the router itself."""
    app = FastAPI()
    app.include_router(admin_router, include_in_schema=True)
    urls: list[str] = []
    for path, operations in app.openapi()["paths"].items():
        if "get" not in operations:
            continue
        if "{" not in path:
            urls.append(path)
            continue
        assert path in _PARAMS, f"add {path} to _PARAMS so its page is checked"
        urls += [re.sub(r"\{[^}]+\}", value, path) for value in _PARAMS[path]]
    return sorted(urls)


def _audit_rows() -> list[dict]:
    codes = [200, 301, 404, 500]
    rows = []
    for i, status in enumerate([*sorted(VALIDATION_STATUSES), None]):
        rows.append(
            {
                "timestamp": _NOW,
                "client_ip": "10.0.0.1",
                "method": "POST",
                "endpoint": "/api/v2/validate",
                "status_code": codes[i % len(codes)],
                "latency_ms": 50,
                "provider": "usps",
                "validation_status": status,
                "cache_hit": [True, False, None][i % 3],
                "error_detail": None,
                "raw_input": RAW_ADDRESS if i else None,
            }
        )
    return rows


def _group(status: str, i: int = 0) -> dict:
    return {
        "raw_address": f"{RAW_ADDRESS} #{i}" if i else RAW_ADDRESS,
        "raw_hash": f"{i:x}" * 64 if i else RAW_HASH,
        "rollup_status": status,
        "failure_types": ["repeated_label_error"],
        "count": 3,
        "first_seen": _NOW,
        "last_seen": _NOW,
        "notes": None if i else "checked by hand",
        "batch_slugs": [] if i else [BATCH_SLUG],
    }


def _stats() -> dict:
    codes = {200: 5, 301: 1, 404: 2, 500: 1}
    statuses = dict.fromkeys(VALIDATION_STATUSES, 1)
    breakdown = {"/parse": 1, "other": 2}
    return {
        "total": 9,
        "last_7d": 9,
        "last_24h": 9,
        "requests_all": 9,
        "error_rate": 11.0,
        "cache_hit_rate": 40.0,
        "avg_latency_ms": 12,
        "rate_limited_24h": 2,
        "rate_limited_all": 2,
        "endpoint_breakdown": {"all": breakdown, "7d": breakdown, "24h": breakdown},
        **{f"status_codes_{p}": codes for p in ("all", "7d", "24h")},
        **{f"validation_statuses_{p}": statuses for p in ("all", "7d", "24h")},
    }


def _batch(status: str = "active") -> dict:
    return {
        "id": "01KMV1103Q0000000000000000",
        "slug": BATCH_SLUG,
        "description": "Unit designators",
        "targeted_failure_pattern": "repeated_label_error",
        "status": status,
        "current_step": "label",
        "manifest_path": "training/batches/multi-unit",
        "upstream_pr": None,
        "assigned_count": 1,
        "created_at": _NOW,
        "activated_at": _NOW,
        "deployed_at": None,
        "closed_at": None,
    }


def _submission() -> dict:
    return {
        "id": 1,
        "raw_address": RAW_ADDRESS,
        "failure_type": "repeated_label_error",
        "failure_reason": "STE repeated",
        "parsed_tokens": [["STE", "OccupancyIdentifier"]],
        "recovered_components": {"unit": "1"},
        "created_at": _NOW,
        "status": "new",
        "endpoint": "/api/v2/parse",
        "api_version": "2",
        "provider": "usps",
    }


def _mocks() -> dict:
    """Every query the admin views make -> what it returns; 120 rows, so 3 pages."""
    audit = AsyncMock(return_value=(_audit_rows(), 120))
    quota = Mock(return_value=[{"provider": "usps", "limit": 500, "remaining": 460}])
    usage = AsyncMock(return_value={"usps": 40})
    groups = [_group(s, i) for i, s in enumerate(["new", "assigned", "rejected", "mixed"])]
    assigned = {
        "raw_hash": RAW_HASH,
        "raw_address": RAW_ADDRESS,
        "submission_count": 3,
        "last_seen": _NOW,
        "assigned_at": _NOW,
        "assigned_by": "admin@test.example.com",
    }
    return {
        "dashboard.get_dashboard_stats": AsyncMock(return_value=_stats()),
        "dashboard.get_sparkline_data": AsyncMock(return_value={"requests_all": [1, 2, 3]}),
        "dashboard.get_provider_daily_usage": usage,
        "dashboard.get_quota_info": quota,
        "audit_views.get_audit_rows": audit,
        "endpoints.get_audit_rows": audit,
        "endpoints.get_endpoint_stats": AsyncMock(return_value=_stats()),
        "providers.get_audit_rows": audit,
        "providers.get_provider_stats": AsyncMock(return_value=_stats()),
        "providers.get_provider_daily_usage": usage,
        "providers.get_quota_info": quota,
        "candidates.get_candidate_groups": AsyncMock(return_value=(groups, 120)),
        "candidates.get_candidate_group": AsyncMock(return_value=_group("new")),
        "candidates.get_candidate_submissions": AsyncMock(return_value=[_submission()]),
        "candidates.get_assignable_batches": AsyncMock(return_value=[_batch()]),
        "batches.list_batches": AsyncMock(return_value=[_batch()]),
        "batches.get_batch_by_slug": AsyncMock(return_value=_batch()),
        "batches.get_batch_candidates": AsyncMock(return_value=[assigned]),
        "partials.get_new_candidate_count": AsyncMock(return_value=3),
    }


def _empty_mocks() -> dict:
    """The same queries with nothing to list."""
    audit = AsyncMock(return_value=([], 0))
    group = {**_group("new"), "notes": None, "batch_slugs": [], "failure_types": []}
    return _mocks() | {
        "dashboard.get_sparkline_data": AsyncMock(return_value={}),
        "audit_views.get_audit_rows": audit,
        "endpoints.get_audit_rows": audit,
        "providers.get_audit_rows": audit,
        "candidates.get_candidate_groups": AsyncMock(return_value=([], 0)),
        "candidates.get_candidate_group": AsyncMock(return_value=group),
        "candidates.get_candidate_submissions": AsyncMock(return_value=[]),
        "candidates.get_assignable_batches": AsyncMock(return_value=[]),
        "batches.list_batches": AsyncMock(return_value=[]),
        "batches.get_batch_candidates": AsyncMock(return_value=[]),
        "partials.get_new_candidate_count": AsyncMock(return_value=0),
    }


@contextmanager
def admin_data(client: TestClient, *, empty: bool = False) -> Iterator[None]:
    """Give the admin views a fake engine and the mocked rows above."""
    state = client.app.state  # type: ignore[union-attr]
    original = getattr(state, "engine", None)
    state.engine = "fake-engine"
    try:
        with ExitStack() as stack:
            for name, mock in (_empty_mocks() if empty else _mocks()).items():
                stack.enter_context(patch(_ADMIN + name, mock))
            yield
    finally:
        state.engine = original
