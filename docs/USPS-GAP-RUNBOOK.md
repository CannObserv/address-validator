# USPS gap runbook

For when USPS is off and validation runs on Google alone. Providers, quotas and billing:
[VALIDATION-PROVIDERS.md](VALIDATION-PROVIDERS.md).

Since 2026-08-01 USPS requires a signed license agreement, an order form and an Enterprise Payment
System (EPS) account, and bills by usage. Our license was executed 2026-07-06. Design doc:
`docs/plans/2026-07-02-usps-enhanced-api-switch-design.md`. The Enhanced spec (v3.3.1) kept the servers,
the `/address` path and `DPVConfirmation`/`vacant`, so the provider needed no changes. New
`additionalInfo` indicators are recon targets (GH #122).

## Switch to Google-only

Do this when USPS rejects our OAuth credentials (401/403 → `ProviderBadRequestError`,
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

## When to restore

This depends on why USPS is off:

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
exit code:** any anomaly, even a new portal link, exits 1 and comments on GH #155 (closed).

## Restore

Restore, then repeat step 2 above and expect `provider=usps,google`:

```bash
sudo sed -i 's/^VALIDATION_PROVIDER=.*/VALIDATION_PROVIDER=usps,google/' /etc/address-validator/.env
sudo systemctl restart address-validator
```

Only after that restart, purge what Google-only cached without a DPV code (`undetermined`, `invalid`,
`not_found`; GH #262). Otherwise USPS isn't asked about those for up to `VALIDATION_CACHE_TTL_DAYS`.
Set `gap` to when the gap began:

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

## During the gap

`validation.provider="google"` on all rows,
DPV codes still populated via CASS (`enableUspsCass: true`), Google daily
quota (default 160/day) becomes the binding limit — watch for
`ProviderAtCapacityError` 429s.
