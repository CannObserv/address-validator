# Validation Providers

## Full env var reference

| Variable | Values / Type | Default | Notes |
|---|---|---|---|
| `VALIDATION_PROVIDER` | `none`, `usps`, `google`, comma-sep list | `none` | Comma-sep = ordered fallback chain |
| `USPS_CONSUMER_KEY` | string | — | USPS OAuth2 client ID |
| `USPS_CONSUMER_SECRET` | string | — | USPS OAuth2 client secret |
| `USPS_RATE_LIMIT_RPS` | float ≥ 1 | `5.0` | USPS per-second soft window |
| `USPS_DAILY_LIMIT` | positive int | `10000` | USPS per-day soft window: queues up to the latency budget. Production: `140`, a spend control ([Billing](#billing-and-the-spend-ceiling-gh-404)) |
| `USPS_API_BASE` | http(s) URL | `https://apis.usps.com` | Scheme+host for USPS API; override for TEM (`https://apis-tem.usps.com`) or Enhanced API host switch (#155). Paths (`/oauth2/v3/token`, `/addresses/v3/address`) are fixed. |
| `GOOGLE_PROJECT_ID` | string | — | GCP project; auto-discovered from ADC if unset |
| `GOOGLE_RATE_LIMIT_RPM` | positive int | `5` | Google per-minute soft window |
| `GOOGLE_DAILY_LIMIT` | positive int | `160` | Auto-discovered from Cloud Quotas; env var is fallback |
| `GOOGLE_QUOTA_RECONCILE_INTERVAL_S` | positive float | `900` | Seconds between quota reconciliation runs |
| `VALIDATION_LATENCY_BUDGET_S` | positive float | `1.0` | Max seconds a request may queue before overflow to next provider |
| `VALIDATION_CACHE_DSN` | PostgreSQL DSN | — | Required when `VALIDATION_PROVIDER` is non-null |
| `VALIDATION_CACHE_TTL_DAYS` | non-negative int | `30` | Days before re-validating via live provider; `0` = no expiry |
| `AUDIT_RETENTION_DAYS` | non-negative int | `90` | Days to retain audit_log rows before archival |
| `AUDIT_ARCHIVE_BUCKET` | GCS bucket name | — | Required for archival |
| `AUDIT_ARCHIVE_PREFIX` | string | `audit/` | GCS key prefix for archived rows |
| `AUDIT_IP_HMAC_KEY_ID` | `[A-Za-z0-9._-]{1,32}` | — | Required by the archiver; stamped on every archived row as `client_ip_key_id` (#233). The key itself is not an env var: `/etc/address-validator/audit-ip-hmac.key` (root, 0600) via `LoadCredential=`, and `AUDIT_IP_HMAC_KEY` set anywhere is refused (#352). Rotation/shredding: `infra/audit_ip_hmac.py` |
| `CUSTOM_MODEL_PATH` | absolute path | — | Path to `.crfsuite` model file; unset = bundled usaddress model |

## DPV status mapping

| DPV code | `validation.status` | Meaning |
|---|---|---|
| `Y` | `confirmed` | Fully confirmed delivery point |
| `D` | `confirmed_missing_secondary` | Building confirmed; unit/apt missing |
| `S` | `confirmed_bad_secondary` | Building confirmed; unit supplied but not confirmed |
| `N` | `not_confirmed` | Address not found in USPS database |
| (none / blank / unknown) | `undetermined` | Provider answered HTTP 200 without a DPV determination; the chain tries the next provider (GH #250). An unknown code is dropped from the response and logs a WARNING once per distinct code (GH #254) |

Google differs for none/blank: its docs define a missing `dpvConfirmation` as "not submitted for DPV confirmation", so that answer takes the non-CASS verdict path (`invalid`/`not_found`, see [Google provider](#google-provider)). It is `undetermined` when there is no `postalAddress` or granularity either, and when the verdict is `addressComplete`: that says the components are consistent, not that USPS delivers there, and Google's own logic sends an empty DPV to FIX (GH #262). Non-US answers have no DPV, so there `addressComplete` is `confirmed`. An unknown Google code is `undetermined`, as for USPS.

`unavailable` means no provider is configured (`VALIDATION_PROVIDER=none`); it is never a per-address outcome. An outage surfaces as HTTP 429, not as a status: a chain skips a provider that is rate-limited, over local quota, failing (5xx) or unreachable, and returns 429 when no provider answers and at least one failed that way. A single provider is used without a chain; the route maps its `ProviderRateLimitedError`, `ProviderAtCapacityError` and `ProviderTransientError` to the same 429, with that error's `retry_after_seconds` as `Retry-After` (GH #268).

## Secondary unit sent to providers

Both providers get one secondary unit, not the whole standardized `address_line_2` (`services/validation/secondary.py`, GH #287). USPS's `secondaryAddress` (and Google's CASS check) reads a single unit, so a multi-unit line 2 answered DPV `D` and was echoed back unmatched. The rule, for US Pub 28 input only:

- a designator outside Pub 28 (`SMP`, kept on line 2 by #129) is not sent; `SMP 2` alone sends no secondary
- a specific unit beats a container (`BLDG 1 STE 100` → `STE 100`)
- among equals, the first unit on line 2 wins (`UNIT 3 STE 4` → `UNIT 3`, `# 5 # 6` → `# 5`)
- a unit number with no designator gets one as the standardizer's occupancy slot does: a leading designator word is split out (`SMP 2 SUITE 5` → `STE 5`), else `#` (`SMP 2 7` → `# 7`)
- a range or list of identifiers sends its first (GH #289): a comma list (`STE 100, 101` → `STE 100`), space-separated numbers (`UNIT 5 6` → `UNIT 5`), or a numeric range whose sides are the same width and ascend (`STE 100-102` → `STE 100`). Other hyphenated ids are one identifier and sent whole (`STE A-1`, `STE 2-100`, `STE 9-1`) — a heuristic; a real `2-3` unit is sent as `# 2`

This narrowing leaves standardize output unchanged. The response carries a warning naming what was sent ([WARNINGS.md](WARNINGS.md)), and the cache `pattern_key` includes the narrowed unit so old answers to the full line are not reused; every other key is unchanged.

## Configuring providers

Set `VALIDATION_PROVIDER` in `/etc/address-validator/.env`:

```
# Single provider
VALIDATION_PROVIDER=usps

# Fallback chain — USPS primary, Google secondary
VALIDATION_PROVIDER=usps,google
```

When a provider is rate-limited (HTTP 429 after all retries), the next provider in the comma-separated list is tried. If all providers are exhausted, the `/api/v2/validate` endpoint returns HTTP 429 with a `Retry-After` header (see [Retry-After on exhaustion](#retry-after-on-exhaustion)). The chain also moves on after a 400 or an `undetermined` answer; see [Fallback chain internals](#fallback-chain-internals).

## USPS provider

- API: USPS Addresses API v3. Spec archived at `docs/usps-addresses-v3r2_4.yaml`;
  the Enhanced spec live in production is `docs/usps-enhanced-addresses-v3r2.yaml`.
  **Vendoring a new spec revision is a two-file change** — add/replace the YAML *and*
  repoint the matching entry in `.socraticodecontextartifacts.json`. A stale path there
  is skipped silently by the SocratiCode server (short artifact count, no error), and
  blocks `mcp-driver.mjs` until `INDEX_TIMEOUT_MS`. Verify with
  `node skills-vendor/gregoryfoster-skills/skills/init-socraticode/scripts/mcp-driver.mjs validate-manifest .`
  then re-run `codebase_context_index`.
- Auth: OAuth2 client credentials. Token cached 55 min in-process (`asyncio.Lock` prevents concurrent refresh races).
- Rate limit: multi-window quota guard — per-second soft window (default 5 req/s), per-day soft
  window (default 10 000/day). Configurable via `USPS_RATE_LIMIT_RPS` and `USPS_DAILY_LIMIT`.
- 429 retry: up to 3 retries with `Retry-After` header support; falls back to exponential backoff (1 s base, ×2 per attempt + jitter).
- Register at https://developer.usps.com.

### Billing and the spend ceiling (GH #404)

Fees per the [Addresses API Tech Sheet](https://postalpro.usps.com/Addresses_API_Tech_Sheet) (2026-08-13), by calls per month:
1–2,000 → $10 flat; 2,001–10,000 → $4.50/1K; 10,001–50,000 → $4.25/1K; over 50,000 → $4.00/1K.
The whole month bills at **one** tier, and partial thousands round up (2,001 calls → $13.50). Debited
from the EPS trust early in the month for the prior month. In the EPS transaction report, `Detail`
on an "Addresses API Fee" row is that month's call count. It matches `audit_log` validate cache misses
(all providers, plus errors: `provider` names the final answerer, so a USPS call that fell through
to Google shows as `google`) within ~1%. No rate limits are published.

- **Production runs `USPS_DAILY_LIMIT=140`** so the bill stays under $25 a month: 140 × 31 = 4,340 calls → $22.50.
  The cap is a backstop, not a hard ceiling. `QuotaWindow` lives in memory and starts full on every
  restart, and calls over the cap fall through to Google. The bill is held by the clients' own budgets
  (wslcb-licensing-tracker's `DAILY_VALIDATION_LIMIT`).
- Size any volume change in dollars, not quota. A 10,001-call month costs $46.75.

### Enhanced Addresses API: gap runbook

Since 2026-08-01 USPS requires a signed Addressing API License Agreement, an Order Form and an
Enterprise Payment System (EPS) account, and bills by usage. Our license was executed 2026-07-06.
Design doc: `docs/plans/2026-07-02-usps-enhanced-api-switch-design.md`.

Production runs the Enhanced spec (v3.3.1, vendored at `docs/usps-enhanced-addresses-v3r2.yaml`):
same servers and `/address` path as before, `DPVConfirmation`/`vacant` retained, so the provider
needed no changes. New
`additionalInfo` indicators are recon targets (GH #122).

**Switch to Google-only** when USPS rejects our OAuth credentials (401/403 → `ProviderBadRequestError`,
logged as `operator action required`) or has to be switched off, as in the billing freeze of
2026-08-02 to 08-06:

```bash
# 1. Flip production to Google-only
sudo sed -i 's/^VALIDATION_PROVIDER=.*/VALIDATION_PROVIDER=google/' /etc/address-validator/.env
sudo systemctl restart address-validator

# 2. Verify: health, then the provider in use (health never names it) — expect provider=google
curl -s http://localhost:8000/api/v2/health | jq .
journalctl -u address-validator -g 'validate_config: provider' -n 1 --no-pager
```

**When to restore** depends on why USPS is off:

- **Billing:** once billing is resolved. The canary can't show that: it passed minutes before the
  2026-08-02 switch-off. Don't run it during a freeze; each run makes a billable USPS call.
- **Rejected credentials:** once a canary run logs `oauth: ok` and `address: ok`. Nothing schedules
  `scripts/usps_canary.sh`; run it by hand:

```bash
/home/exedev/address-validator/scripts/usps_canary.sh
tail /home/exedev/address-validator/scratch/usps-canary.log
```

It reads the production credentials itself and probes OAuth, a live `/address` call (cache bypassed,
no DB writes), both vendored spec checksums and the portal's spec links. **Judge by the log, not the
exit code:** any anomaly exits 1 and comments on GH #155 (closed), and every run from 2026-08-07 to
2026-10-09 flagged a new portal link, which is not an outage.

**Restore**, then repeat step 2 and expect `provider=usps,google`:

```bash
sudo sed -i 's/^VALIDATION_PROVIDER=.*/VALIDATION_PROVIDER=usps,google/' /etc/address-validator/.env
sudo systemctl restart address-validator
```

Only after that restart, purge what Google-only cached without a DPV code (`undetermined`, `invalid`, `not_found`;
GH #262). With no chain, nothing keeps those answers out of the cache, so USPS would not be asked
about them for up to `VALIDATION_CACHE_TTL_DAYS`. Set the gap's start, pointers first:

```sql
-- sudo -u postgres psql -d address_validator
\set gap '2026-08-02 16:00+00'
BEGIN;
CREATE TEMP TABLE gap_rows ON COMMIT DROP AS SELECT canonical_key FROM validated_addresses
  WHERE provider = 'google' AND country = 'US' AND dpv_match_code IS NULL AND validated_at >= :'gap';
DELETE FROM query_patterns WHERE canonical_key IN (SELECT canonical_key FROM gap_rows);
DELETE FROM validated_addresses WHERE canonical_key IN (SELECT canonical_key FROM gap_rows);
COMMIT;
```

During a Google-only gap: `validation.provider="google"` on all rows,
DPV codes still populated via CASS (`enableUspsCass: true`), Google daily
quota (default 160/day) becomes the binding limit — watch for
`ProviderAtCapacityError` 429s.

## Google provider

- API: Google Address Validation API. Single POST with `enableUspsCass: true`.
- Auth: Application Default Credentials (ADC) — no API key. Required IAM roles:
  - `roles/addressvalidation.user` — call the Address Validation API
  - `roles/cloudquotas.viewer` — read quota limits at startup
  - `roles/monitoring.viewer` — read current usage from Cloud Monitoring
- Rate limit: multi-window quota guard — per-minute soft window (default 5 req/min), per-day
  window with fixed midnight PT reset (not rolling 86400 s). Daily limit discovered from
  the Cloud Quotas API; `GOOGLE_DAILY_LIMIT` is only the fallback when that fails. Configurable via `GOOGLE_RATE_LIMIT_RPM`
  and `GOOGLE_DAILY_LIMIT`.
- 429 retry: same retry/backoff policy as USPS (up to 3 retries, `Retry-After` + exponential backoff).
- Populates `latitude`/`longitude`. Surfaces three verdict flags as warnings.
- Component source (GH #263): with a CASS DPV code the fields come from `uspsData.standardizedAddress` and `components` is `spec: "usps-pub28"`. Without one (non-CASS fallback, and all non-US answers) they are Google's `postalAddress` text — mixed case, Google's own abbreviations (`Hbr`, `WA-28`) — so `components` is `spec: "raw"`, `spec_version: "1"`. The client reports the source as `cass_standardized`; the provider labels from it, never from the country. On the US non-CASS path the ZIP+4 extension is dropped: Google echoes the input's (`-0000`, or the ZIP's last four digits) and nothing verified it.
- Secondary unit (GH #126/#127): the unit line is folded into the request's single `addressLines[0]` (e.g. `"9 BENNY DR LOT B"`). On the response side:
  - **CASS-confirmed** (`dpvConfirmation` present) → unit comes back in `uspsData.standardizedAddress.secondAddressLine`.
  - **Non-CASS fallback** (`dpvConfirmation` absent or blank) and **non-US** (`_map_response_international`) → Google echoes street + unit folded into one `postalAddress.addressLines` element. Both paths split the folded unit back into `address_line_2` (via `_split_folded_unit`) by matching the unit we sent (case-insensitive suffix; echoed casing preserved). If Google reformats the unit so the suffix no longer matches, the unit stays in `address_line_1` (no loss — it also survives in `validated`).

## Cache TTL

`VALIDATION_CACHE_TTL_DAYS` (default `30`) — days after which a cached result is re-validated via the live provider. Set to `0` to disable expiry (entries live indefinitely; backward-compatible opt-out).

The TTL is checked against `validated_addresses.validated_at`, which records when a live provider last returned and stored this canonical result. This timestamp is **not** refreshed by cache hits — a frequently-queried entry still expires after `VALIDATION_CACHE_TTL_DAYS` days.

The TTL is enforced both at lookup time (expired rows treated as a miss) and by the daily `cache-sweep` timer, which physically deletes rows older than this window (`infra/sweep_cache.py`). Set to `0` to disable expiry and sweeping entirely.

## Pipeline-version invalidation (#145)

Each `validated_addresses` row is stamped with the composite pipeline version
(`{PIPELINE_CODE_VERSION}+{model fingerprint}`, see
`src/address_validator/core/pipeline_version.py`) that produced it. At lookup time a
mismatched (or NULL) stamp is treated as a miss — the row is lazily re-validated via the
live provider, independent of TTL. Re-validation that reproduces the same canonical
output rescues the row with a fresh stamp; otherwise the stale row's `validated_at`
stops advancing and the daily sweep reaps it.

Invalidation triggers:

- **Code changes** to parse/standardize output — hand-bump `PIPELINE_CODE_VERSION`
  (the golden-corpus drift test `tests/unit/test_pipeline_output_pin.py` fails if you
  forget).
- **CRF model redeployment** via `CUSTOM_MODEL_PATH` — automatic; the fingerprint is a
  sha256 prefix of the loaded `.crfsuite` file, so retrains invalidate with zero code
  change. The bundled model fingerprints as `bundled-<usaddress version>`.

Granularity is deliberately coarse: any bump lazily invalidates **all** cached rows
(re-validated on next access; never-accessed rows just age out). No bump → zero
hit-rate impact.

**Deploy note:** migration 019 leaves existing rows NULL (= mismatch everything). Run
`uv run python scripts/db/backfill_pipeline_version.py --apply` once at deploy — with
the same `CUSTOM_MODEL_PATH` the service uses — to stamp existing rows and avoid a
day-one hit-rate cliff.

`last_seen_at` continues to track query frequency for observability and is unrelated to expiry.

**Schema migrations**: Managed by Alembic. `get_engine()` runs `alembic upgrade head` automatically on first call at startup. To migrate data from a prior SQLite cache, run `scripts/db/migrate_sqlite_to_postgres.py` after applying migrations.

## Dynamic quota querying

USPS has no real-time quota endpoint — client-side quota guards and 429 detection are the only mechanism.

Google quota is reconciled dynamically via two GCP APIs:
- **Cloud Quotas API** — reads the current daily limit for the Address Validation API quota dimension
- **Cloud Monitoring API** — reads cumulative usage for the current calendar day (midnight PT reset)

**Boot sequence:** on provider construction, `gcp_quota_sync.py` calls Cloud Quotas to discover the
daily limit (it wins over `GOOGLE_DAILY_LIMIT`, the fallback), then calls Cloud Monitoring to seed the
current usage into `FixedResetQuotaWindow` so the guard starts with the correct remaining tokens.

**Periodic reconciliation:** `run_reconciliation_loop()` runs as a background asyncio task, invoking
`reconcile_once()` every `GOOGLE_QUOTA_RECONCILE_INTERVAL_S` seconds (default 900). Each run
re-reads Cloud Monitoring usage and calls `adjust_tokens()` on the daily window. Reconciliation only
adjusts tokens **downward** — it never grants additional tokens beyond what the window's own refill
logic would allow. The task is cancelled on application shutdown.

## Fallback chain internals

**Country routing (GH #260).** A US-only provider (`supports_non_us = False`: USPS) is asked only
about `US_POSTAL_COUNTRIES` (`core/countries.py`: `US`, `PR`, `GU`, `VI`, `AS`, `MP`). For any
other country it is skipped outright — not called, not counted as a failure — so a CA request
under `usps,google` goes straight to Google.

**US territories (GH #281).** Send `country=US` with the territory as the state: `PR` (or `GU`,
`VI`, `AS`, `MP`; full names work too) in `address`, or as the `administrative_area` component
(`state` under `component_profile=usps-pub28`). The response's `region` echoes the code. That takes every US branch: Pub 28 standardization, USPS DPV, Google CASS,
the #258 hold rule, the secondary check. A territory code *as* `country` is not rerouted; every
422 below is `country_not_supported` with a message naming the `country=US` path:
- `/parse`, `/standardize` → 422, any input;
- `/validate` raw string → 422;
- `/validate` `components` → works, unstandardized: the non-US path (`build_non_us_std`, spec
  `raw`), no CASS, non-US hold rule; 422 under a US-only provider — prefer `country=US`.

**Known limit:** Puerto Rico's `urbanization` is not modelled (`docs/usps-pub28.md`). USPS uses
it to tell same-street addresses apart within one ZIP, so some PR addresses may come back
`undetermined` or ambiguous.

`ChainProvider` catches `ProviderRateLimitedError` (upstream HTTP 429 after retries),
`ProviderAtCapacityError` (local quota exhausted before sending) and `ProviderTransientError`
(upstream 5xx, a network failure — connect error, timeout — that the client wraps, GH #257, or a
2xx body that is not a JSON object or a USPS token response without a usable `access_token`/`expires_in`, GH #271,
or one with a field of the wrong JSON type, GH #278)
and delegates to the next provider. It also catches `ProviderBadRequestError` (upstream HTTP
400, e.g. USPS or Google rejecting a malformed input) and tries the next provider; only if every
provider in the chain raises `ProviderBadRequestError` does the route handler return
`validation.status="error"`. Nothing else is caught, so a client must never leak a raw `httpx2`
exception: it would skip the remaining providers and return HTTP 500.

### Retry-After on exhaustion

The 429's `Retry-After` is the **minimum** `retry_after_seconds` across the providers that failed
transiently — the soonest any of them could answer, whatever the chain order (GH #270). Each
error's value, rounded up to whole seconds by the route (a single provider's 429 carries its own
error's value, GH #268):

| Error | `retry_after_seconds` |
|---|---|
| `ProviderRateLimitedError` | last backoff delay (upstream `Retry-After`, else exponential backoff) |
| `ProviderTransientError` | `1.0` |
| `ProviderAtCapacityError`, soft window over `VALIDATION_LATENCY_BUDGET_S` | the wait the guard rejected — e.g. USPS daily window drained: time until it refills one token (`86400 / USPS_DAILY_LIMIT` s from empty) |
| `ProviderAtCapacityError`, hard window exhausted | time until every window holds a token; for Google's daily window, time until midnight PT — hours |

An `undetermined` answer (HTTP 200, no DPV — USPS returns a blank `DPVConfirmation` for addresses
it cannot match to a delivery point) is a **soft miss** (GH #250): the chain holds it and tries
the next provider. For US input, only an answer **with a DPV code** is returned on sight
(GH #258, #275). A Google non-CASS verdict (`invalid`/`not_found`, `dpv_match_code` null) is
**weak**, because Google's own validation logic sends a US answer with an empty
`dpvConfirmation` to FIX: the chain keeps it in a separate slot and asks the next provider too.
A Google CASS `N` is returned on sight. The rule is US-only: non-US answers never carry a DPV
code, so any determined non-US answer is returned on sight. A complete verdict is itself
`undetermined` (GH #262), so it is held. When the chain runs out, precedence is: the first held
`undetermined` answer, then the first weak verdict, whichever provider answered first (a 200
answer beats a 429). If any provider failed transiently along the way, the response carries the
`PROVIDER_FALLBACK_UNREACHABLE` warning and `CachingProvider` does not cache it, so a later
retry can reach the fallback: e.g. USPS 429 → Google `not_found` comes back flagged and
uncached instead of locking USPS out for a full TTL. Otherwise the answer is cached like any
other: USPS 400 → Google `invalid` (a #114 place-name input) is final and cached. With
`google,usps`, every US weak verdict costs a USPS call too; with `usps,google` USPS was already
asked. Each USPS-undetermined address costs one Google call on a cache miss; watch
`GOOGLE_DAILY_LIMIT` when bulk re-checking such addresses.

**Adding a fallback provider to a single-provider config** (e.g. `usps` → `usps,google`): with no
chain, `undetermined` answers are cached, and they keep being served for up to
`VALIDATION_CACHE_TTL_DAYS` without the new fallback ever being asked. To let the fallback see
them right away, purge those rows (pointers first; the FK has no cascade):

```sql
BEGIN;
DELETE FROM query_patterns WHERE canonical_key IN
  (SELECT canonical_key FROM validated_addresses WHERE status = 'undetermined');
DELETE FROM validated_addresses WHERE status = 'undetermined';
COMMIT;
```

## Empty-street raw fallback

When the USPS parser cannot extract a street line from a raw `address` input (e.g. a Google
Places autocomplete string like `"Lynnwood City Hall, 44th Avenue West, Lynnwood, WA, USA"`),
the standardize step produces `address_line_1=""`. The pipeline detects this and substitutes
the raw input string as `address_line_1` before calling the provider, so any geocoding-capable
provider can attempt to resolve it. USPS-only deployments return `validation.status="error"`
(USPS rejects the raw string as non-USPS-formatted); Google-included chains return
`validation.status="invalid"` with a populated `postalAddress` (locality, region, postal code,
geocoded lat/lng) read from Google's response. A warning string
`"Address has no parseable street line; passing raw input to provider"` is added to
`warnings` so callers can distinguish this path from a normally-parsed address.

## Notes

- See `docs/usps-pub28.md` for USPS Pub 28 edition notes and spec version pinning.
- `ProviderRegistry` (`services/validation/registry.py`) builds and owns the providers, their shared HTTP client and the caching wrapper. The lifespan in `main.py` creates one and keeps it on `app.state.registry`. There are no provider singletons to reset: a test builds its own registry. Two log-once sets are process-wide, and fixtures reset them: `_helpers._warned` and `USPSClient._recon_seen_signatures`.
