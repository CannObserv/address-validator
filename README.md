# Address Validator

FastAPI service (v3.0.0) that parses, standardizes, and validates US
addresses per
[USPS Publication 28](https://pe.usps.com/text/pub28/welcome.htm) and
CA addresses via libpostal.

All API routes live under `/api/v2/` and return an `api_version` field
in every response body plus an `API-Version: 2` response header.
Components use ISO 19160-4 element names by default; pass
`?component_profile=usps-pub28` for USPS Pub 28 snake_case names.

## Features

- **Parse** a raw address string into labelled components — US via the
  [usaddress](https://github.com/datamade/usaddress) library, CA via the
  libpostal sidecar.
- **Standardize** US addresses to USPS format: all-caps, official suffix
  abbreviations (Avenue → AVE), directional abbreviations (South → S),
  state abbreviations (Illinois → IL), secondary unit designators
  (Suite → STE), and ZIP code normalization. CA addresses follow Canada
  Post conventions (bilingual EN/FR suffixes and directionals, province
  abbreviations).
- **Intersection support** — `"Hollywood Blvd and Vine St"` →
  `"HOLLYWOOD BLVD & VINE ST"`.
- **Country validation** — requests accept an optional `country` field
  (ISO 3166-1 alpha-2, default `"US"`). `US` and `CA` are supported;
  other valid codes get `422 country_not_supported`, and codes the
  `pycountry` library does not recognise get `422 invalid_country_code`.
  US territories (PR, GU, VI, AS, MP): send `country=US` with the
  territory code as the state; the response's `region` echoes it.
- **API key authentication** — `/api/v2/*` endpoints require an
  `X-API-Key` header; docs remain open.
- **CORS denied by default** — browsers get no cross-origin access until
  `ALLOWED_ORIGINS` grants it (comma-separated origins, or `*`); server-side
  clients are unaffected. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#cors).
- **Health check** — `GET /api/v2/health` for liveness probes.

## Endpoints

| Method | Path                 | Auth | Description                               |
|--------|----------------------|------|-------------------------------------------|
| `POST` | `/api/v2/parse`      | 🔒   | Parse raw address string into components  |
| `POST` | `/api/v2/standardize`| 🔒   | Standardize address to USPS Pub 28 format |
| `GET`  | `/api/v2/health`     |      | Service health check                      |
| `GET`  | `/docs`              |      | Interactive Swagger UI                    |
| `GET`  | `/redoc`             |      | ReDoc API documentation                   |

All `POST` endpoints accept and return `application/json`.  Address
inputs are limited to **1000 characters**.

### `POST /api/v2/parse`

**Request:**

```json
{
  "address": "1600 Pennsylvania Avenue NW, Washington, DC 20500",
  "country": "US"
}
```

The `country` field is optional (defaults to `"US"`).

**Response:**

```json
{
  "input": "1600 Pennsylvania Avenue NW, Washington, DC 20500",
  "country": "US",
  "components": {
    "spec": "usps-pub28",
    "spec_version": "unknown",
    "values": {
      "address_number": "1600",
      "street_name": "Pennsylvania",
      "street_name_post_type": "Avenue",
      "street_name_post_directional": "NW",
      "city": "Washington",
      "state": "DC",
      "zip_code": "20500"
    }
  },
  "type": "Street Address",
  "warnings": [],
  "api_version": "2",
  "warning_codes": []
}
```

The `type` field is one of `"Street Address"`, `"Intersection"`, or
`"Ambiguous"`.  The `warnings` list is populated whenever input is
silently modified during parsing — for example when parenthesized text
is stripped, when repeated address numbers are joined into a range, or
when a unit designator is recovered from a mis-tagged field.  It is
empty on clean input.  `warning_codes` gives each warning's stable
machine-readable code, same length and order (e.g.
`parenthesized_removed`): **match on codes, not on the prose**, which may
change.  See [`docs/WARNINGS.md`](docs/WARNINGS.md) for the
authoritative catalogue of every warning and its code.

The `components` field is a `ComponentSet` containing:

- **`spec`** — machine identifier for the component schema (e.g.
  `"usps-pub28"`).
- **`spec_version`** — edition of the spec the values conform to.
- **`values`** — the labelled address component key/value pairs.

### `POST /api/v2/standardize`

Accepts **either** a raw address string or pre-parsed components.  When
both are provided, `components` takes precedence and `address` is
ignored.

**Request (string):**

```json
{
  "address": "350 Fifth Ave Suite 3300, New York, NY 10118",
  "country": "US"
}
```

**Request (components):**

```json
{
  "components": {
    "address_number": "350",
    "street_name": "Fifth",
    "street_name_post_type": "Ave",
    "occupancy_type": "Suite",
    "occupancy_identifier": "3300",
    "city": "New York",
    "state": "NY",
    "zip_code": "10118"
  },
  "country": "US"
}
```

**Response:**

```json
{
  "address_line_1": "350 FIFTH AVE",
  "address_line_2": "STE 3300",
  "city": "NEW YORK",
  "region": "NY",
  "postal_code": "10118",
  "country": "US",
  "standardized": "350 FIFTH AVE  STE 3300  NEW YORK, NY 10118",
  "components": {
    "spec": "usps-pub28",
    "spec_version": "unknown",
    "values": {
      "address_number": "350",
      "street_name": "FIFTH",
      "street_name_post_type": "AVE",
      "occupancy_type": "STE",
      "occupancy_identifier": "3300",
      "city": "NEW YORK",
      "state": "NY",
      "zip_code": "10118"
    }
  },
  "warnings": [],
  "api_version": "2",
  "warning_codes": []
}
```

The response uses geography-neutral field names: `region` (not `state`)
and `postal_code` (not `zip_code`).  The `standardized` field uses
two-space separators between address lines, matching the USPS
single-line format convention.

### `GET /api/v2/health`

**Response:**

```json
{"status": "ok", "api_version": "2", "database": "ok", "libpostal": "ok", "revision": "dev"}
```

`revision` is the build the service is running: the commit id of its release, or
`dev` from a source checkout.

No authentication required.

## Authentication

All `/api/v2/*` endpoints (except `/api/v2/health`) require an
`X-API-Key` header.  Set the expected key via the `API_KEY` environment
variable:

```bash
export API_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
```

Requests without a valid key receive `401` or `403`.  Swagger (`/docs`)
and ReDoc (`/redoc`) remain open.

```bash
curl -X POST http://localhost:8000/api/v2/standardize \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: YOUR_KEY' \
  -d '{"address": "350 Fifth Ave, New York, NY 10118"}'
```

## Setup

Requires Python ≥ 3.12.  Dependencies are managed with
[uv](https://docs.astral.sh/uv/).

```bash
uv sync                  # install dependencies into .venv/
export API_KEY="your-secret-key"
export PYTHONPATH=src    # the project is not installed into .venv/ (src layout)
uv run uvicorn address_validator.main:app --host 0.0.0.0 --port 8000 \
  --log-config src/address_validator/core/log_config.json
```

`--log-config` routes uvicorn's own `uvicorn`/`uvicorn.access`/`uvicorn.error`
loggers through the same JSON formatter the app uses, so every line on stdout
has the same `{timestamp, level, logger, message, request_id}` shape.  Omit it
and uvicorn's lines fall back to plain text alongside the JSON app records.
`PYTHONPATH=src` is required for both the app import and `--log-config`'s
`"()"` factory reference (the systemd unit sets it from its release).
Set `LOG_LEVEL=DEBUG` to raise app-logger verbosity — uvicorn's `--log-level`
flag does not reach app loggers.  See [`docs/LOGGING.md`](docs/LOGGING.md).

In production, systemd runs a release that `scripts/deploy.sh` built from one
commit on `main` (`deploy/address-validator.service`), never a checkout.  See
[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md#deploying).  The API key is stored in
`/etc/address-validator/.env` and loaded via `EnvironmentFile=`.

## Project Structure

```
src/address_validator/
  main.py                      # FastAPI app, lifespan, exception handlers
  auth.py                      # API key authentication dependency
  models.py                    # Pydantic request/response models (API contract)
  logging_filter.py            # RequestIdFilter — injects request_id into logs
  middleware/
    api_version.py             # Appends API-Version: 2 header on /api/v2/ responses
    audit.py                   # Records every API request to audit_log (fire-and-forget)
    request_id.py              # ULID generation, X-Request-ID header
  core/
    address_format.py          # Canonical single-line address string builder
    countries.py               # SUPPORTED_COUNTRIES (US+CA), VALID_ISO2, check_country()
    errors.py                  # APIError, api_error_response()
    revision.py                # REVISION — the build id /api/v2/health reports
    logging.py                 # build_json_formatter() — single source of the JSON log schema
    log_config.json            # uvicorn --log-config (dictConfig) sharing that formatter
    tls.py                     # trusted() — certifi-only SSLContext for every httpx2 client
  routers/
    deps.py                    # Shared FastAPI dependencies (registry, libpostal client)
    v2/                        # ISO 19160-4 surface; component_profile query param
    admin/                     # Admin dashboard (Jinja2 + HTMX, exe.dev auth)
      queries/                 # SQLAlchemy Core query helpers (audit, candidates, batches, dashboard)
  services/
    parser.py                  # usaddress (US) + libpostal (CA) dispatcher
    standardizer.py            # USPS Pub 28 standardization logic
    country_format.py          # i18naddress → CountryFormatResponse
    audit.py                   # Audit ContextVars + write_audit_row
    training_candidates.py     # Training candidate ContextVars + write_training_candidate
    training_batches.py        # Batch lifecycle state machine + CRUD
    libpostal_client.py        # Async httpx2 client for libpostal sidecar (port 4400)
    street_splitter.py         # Bilingual CA street component splitter
    spec.py                    # ISO 19160-4 spec identifiers
    component_profiles.py      # ISO 19160-4 ↔ USPS Pub 28 key translation
    validation/                # Provider abstraction (USPS, Google, chain, cache, pipeline)
  db/
    engine.py                  # AsyncEngine singleton + Alembic migration runner
    schema_state.py            # Database revision vs the code's: behind, current or ahead
    tables.py                  # SQLAlchemy Core Table definitions
  usps_data/                   # Pub 28 lookup tables (suffixes, directionals, states, units, routes)
  canada_post_data/            # Canada Post lookup tables (provinces, suffixes, directionals)
alembic/                       # Database migrations
docs/                          # Architecture docs, USPS/ISO research, design plans
deploy/                        # systemd units and timers, and the host's config files
infra/                         # The scripts those units run (backup, audit archive, cache sweep, unit-failure → notifier)
openapi.json                   # Committed OpenAPI schema — pinned API contract, drift-tested (#276)
scripts/
  deploy.sh                    # The release deploy: build, check, switch, verify, or switch back
  deploy_hooks.sh              # This repo's settings and checks for it
  deploy_drift.py              # The hourly check for merges never deployed (installed, never edited)
  export_openapi.py            # Regenerates openapi.json from the app
  build/                       # Tailwind CLI build and pre-commit hook
  db/                          # DB maintenance and one-time migration scripts
  model/                       # Training pipeline scripts (identify → contribute)
tests/
  unit/                        # Unit tests
  integration/                 # Integration tests (HTTP endpoints)
  deploy/                      # Unit invariants, and the deploy run on a throwaway host
  js/                          # Vitest + jsdom tests for admin JS
training/                      # Per-batch training artifacts and upstream usaddress data
skills/                        # local skill overrides and symlinks into skills-vendor/
skills-vendor/                 # vendored skill repo submodules
pyproject.toml                 # Project metadata, dependencies, tool config
```

## Standardization Rules Applied

- All output uppercased
- Parenthesized text removed (USPS Pub 28 §354 — not valid in
  standardized addresses; typically wayfinding notes)
- Trailing commas, semicolons, and stray punctuation stripped
- Street suffixes abbreviated (USPS Pub 28 Appendix C)
- Directionals abbreviated (N, S, E, W, NE, NW, SE, SW)
- State names converted to two-letter abbreviations, including the Armed
  Forces "states" (`ARMED FORCES EUROPE` → `AE`; city stays `APO`/`FPO`/`DPO`)
- Route and box types abbreviated (`RURAL ROUTE`/`RFD` → `RR`,
  `STAR ROUTE`/`HCR` → `HC`, `POST OFFICE BOX`/`POB`/`LOCKBOX` → `PO BOX`;
  Pub 28 §24, §25, §28); `CALLER`, `FIRM CALLER`, `BIN` and `DRAWER` too,
  including free text usaddress tags as a name or unit (`DRAWER 42` → `PO BOX 42`)
- Secondary unit designators abbreviated (Suite → STE, Apartment → APT,
  Building/Bldg/Bld → BLDG, etc.)
- Unit identifiers without a designator default to `#`
- Designator words folded into identifiers are extracted
  (e.g. `NO. 16` → `# 16`)
- Both occupancy and subaddress designators preserved when present
- Dual address numbers joined with hyphen (`1804 & 1810` → `1804-1810`)
- Spaced dashes between identifiers rejoined (`STE 100 - 102` → `STE 100-102`;
  not beside a word, lone directional or ordinal); en dashes become `-`
- A floor ordinal beside another unit gets its own unit
  (`STE 100 2ND FLOOR` → line 2 `FL 2ND STE 100`)
- A unit list joined with `&` or `AND` stays on line 2
  (`STE 100 & 101`, `STE 100 AND 101` → `STE 100 & 101`), not an intersection or PO Box
- A `#` (or `NO`) after a named designator is dropped (`APT #4` → `APT 4`);
  a `#` phrase restating the unit collapses (`STE 1 #1` → `STE 1`)
- Periods removed from all components
- ZIP codes normalized to 5-digit or 5+4 format
- Unit designators mis-tagged as city by the parser are recovered
  (e.g. `BASEMENT, FREELAND` → line 2 `BSMT`, city `FREELAND`;
  `BLG A SEATTLE` → line 2 `BLDG A`, city `SEATTLE`)
- Units mis-tagged as a PO Box beside a street are recovered
  (`123 MAIN ST SUITES 100` → line 2 `STE 100`); a real box beside a
  street is left off the lines with a warning
- City and state mis-tagged as a recipient (no ZIP) are recovered
  (`123 MAIN ST BLG A SEATTLE WA` → `BLDG A`, `SEATTLE`, `WA`)
- With no street, line 1 carries the route and box whole
  (`RR 2 BOX 152`, `HC 1 BOX 5`, `PSC 1234 BOX 5678`, `GENERAL DELIVERY`);
  a military route, `GENERAL DELIVERY` or a PO Box designation
  (`DRAWER 42` → `PO BOX 42`) tagged elsewhere, even as the street name,
  or split across fields (`P O DRAWER 42`) is recovered; a name folded
  into the box type (`ACME LOCK BOX 42`) moves to the recipient
- Non-address wayfinding words (e.g. `YARD`) dropped from city
- Line 2 ordering: larger container (BLDG) before specific unit (STE)
- Intersections formatted as `STREET1 & STREET2`

## Testing

```bash
uv run pytest                          # full suite with coverage
uv run pytest --no-cov                 # fast, no coverage
uv run pytest tests/unit/services/test_parser.py # single file
uv run ruff check .                    # lint
uv run ruff format .                   # format
```

Coverage floor: 80% line + branch (enforced by `--cov-fail-under=80`).
