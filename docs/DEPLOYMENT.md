# Deployment

Production runs a **release**, never a checkout (#485). `/srv/address-validator/live` links to `releases/<sha12>`: a `git archive` of one commit on `origin/main` with its own venv, root-owned and read-only. Every `address-validator*` unit runs from `live`. **A merge or a pull deploys nothing**: `scripts/deploy.sh` does. It is the cohort's deploy core, installed and never edited here; this repo's half is `scripts/deploy_hooks.sh`. Why each choice: [the design](plans/2026-12-29-releases-design.md).

## Deploying

From the main checkout, as `exedev`, once CI is green on `main`. It restarts the API (~4 s), so re-read `date -u` first: stay out of the `quiet` ranges and the window in `.skills/patching-hosts`. Nothing enforces that.

```bash
cd /home/exedev/address-validator
export GH_TOKEN=$(grep '^GH_TOKEN=' .env | cut -d= -f2)   # the CI gate asks GitHub with it
git pull --ff-only && bash .skills/doctor.sh && uv sync   # the script, the skills pin, the hand-run scripts' venv
setsid -w scripts/deploy.sh          # origin/main's tip; setsid: a tool timeout can't stop it halfway
scripts/deploy.sh <sha12>            # an older build: this is the rollback
scripts/deploy.sh --verify <sha12>   # restart and prove the build already live
scripts/deploy.sh --build-only       # build it, switch nothing
scripts/deploy.sh --skip-ci          # GitHub can't answer: an emergency, journaled
journalctl -t address-validator-deploy -n 20
curl -s http://localhost:8000/api/v2/health | jq -r .revision   # the build that is running
```

| Exit | Meaning |
|---|---|
| 0 | Deployed and verified |
| 1 | Refused, or failed and switched back to a build that answers |
| 4 | Left on a build that does not answer: the message says what to run |

- **Before the switch** it builds, imports the app and every script a unit runs, loads the custom model, checks `CUSTOM_MODEL_PATH` names a model in the release, and migrates (`address-validator-migrate@<sha12>`; `journalctl -t address-validator-migrate`). Any failure leaves production as it was.
- **After it,** it installs each unit that changed and restarts the API. It needs `/api/v2/health` to say `ok` for `status` and `database` and to name the build, and no fall back to the bundled model in the new process's journal. Otherwise it puts the old link and units back.
- **It never runs a oneshot**: that could delete rows. `OnFailure=` and the co-status monitors report those.
- **A new unit is installed, not enabled**, and a removed one is named, not deleted: both are the operator's.
- **Migrations are expand-only**, so the previous build still runs: [SENSITIVE-AREAS.md](SENSITIVE-AREAS.md). A database ahead of the code is left alone.
- **An installed unit is never edited by hand**: change `deploy/`, merge, deploy. `tests/deploy/test_deploy_units.py` compares each with the live release's.
- **An hourly drift check** alerts when merged code has waited over 8 h for a deploy, or this host no longer matches the live release ([TIMERS.md](TIMERS.md)).
- **The patching scripts** `patching-hosts-due` and `-report` run from the release too, so a skills bump reaches them at the next deploy ([TIMERS.md](TIMERS.md)).

If the API is crashlooping, run `journalctl -u address-validator -n 50` and read the **whole** traceback. `Unable to configure formatter 'json'` is usually a `ModuleNotFoundError` several frames up. It stops after 10 starts in 600s (manual restarts count): the unit stays `failed` and alerts once ([TIMERS.md](TIMERS.md), #248). Then `sudo systemctl reset-failed address-validator && sudo systemctl start address-validator`.

## Common operations

```bash
# Tail logs (structured JSON, one object per line — see docs/LOGGING.md)
journalctl -u address-validator -f

# Tail logs, pretty-printed / filtered by request
journalctl -u address-validator -f -o cat | jq -c '{t:.timestamp, l:.level, rid:.request_id, m:.message}'
journalctl -u address-validator -o cat | jq 'select(.request_id == "<ULID>")'

# Install pre-commit hooks (ruff + Tailwind CSS build)
uv run pre-commit install
```

### Host configs

What the deploy compares after every run and never installs: `HOST_CONFIGS` in `scripts/deploy_hooks.sh` names each file in `deploy/` and its installed path. When a deploy says one differs, install it from the main checkout, in a window:

```bash
# libpostal sidecar: not a release unit. A restart reloads its 1.9 GB model
sudo install -m 644 deploy/libpostal.service /etc/systemd/system/ && sudo systemctl daemon-reload
sudo systemctl enable --now libpostal    # first install only

# needrestart drop-in (apt's hook lists restarts, never performs them)
sudo install -m 644 deploy/needrestart.conf.d/address-validator.conf /etc/needrestart/conf.d/

# Third-party apt pins (NodeSource, Tailscale scoped to their packages)
sudo install -m 644 deploy/apt-preferences.d/address-validator /etc/apt/preferences.d/
```

`gh`'s apt files: [PATCHING.md](PATCHING.md#github-cli). The journald drop-in: [Journal](#journal). The memory drop-ins, sysctl and earlyoom: [HOST-MEMORY.md](HOST-MEMORY.md#reservations).

## Worktree bootstrap

**Every worktree provisions its own venv.** This box sets
`.skills/worktree_venv=none` (read by `worktree-create.sh` from the primary
checkout), so no worktree gets a `.venv` symlink and none can reach the main checkout's
venv, which the hand-run scripts use. After creating a worktree — by the script or any
other route, including the Claude Code Agent tool's `isolation: "worktree"` —
provision it once:

```bash
uv sync                    # venv — before the first test run
bash .skills/doctor.sh     # vendored skills + hooks — before the first skill call
```

Both, every time. A fresh worktree is missing **two** things, and only the first
one announces itself.

`worktree-create.sh` announces the missing venv on stderr rather than leaving you
to discover it:

```
NOTE: .skills/worktree_venv=none — no .venv linked into <path>; provision one there
```

### Why `bash .skills/doctor.sh` is the other half (GH #203)

A worktree checks out the repo's committed symlinks but **not** its submodules.
Every `skills/`, `.claude/skills/`, and `.claude/hooks/` entry is a symlink into
`skills-vendor/`, so in a fresh worktree all of them dangle — measured on
2026-08-23: **38 broken links** (17 `skills/`, 17 `.claude/skills/`, 4
`.claude/hooks/`). Until the doctor runs, that worktree has **no vendored skills
and no working hooks**: `/reviewing-code`, `/using-git-worktrees`
and the rest cannot resolve their `scripts/` directory, and there is no
`~/.claude/skills` on this box to fall back to.

`.skills/doctor.sh` is installed as a **real file, never a symlink**, precisely
so it still runs in that state. It initializes the submodules and heals all 38:

```
doctor: dangling symlinks detected — initializing submodules...
```

Cost: **~2 s** and ~6.6 MiB per worktree (two shallow submodule clones).

**It self-heals on the main paths.** The Phase 1 preflight of every
`reviewing-*` / `shipping-*` skill invokes the doctor, so a worktree that
reaches a review or a ship repairs itself. The gap this bootstrap closes is
only the window *before* that first preflight — where the visible symptom is
`tests/unit/test_socraticode_prefetch_sync.py` failing on a dangling hook.
Those two failures are a **canary, not noise**: they mean the vendored skills
in that worktree are unreachable too.

### Why `none` and not `link` (GH #201 — settled, do not re-litigate)

`link` shares **one mutable environment** between every worktree and the main
checkout. `uv add` in a worktree installs into it; `uv sync` **prunes** any
package absent from that branch's lockfile. Until #485 the API ran from that
venv, so a prune crashlooped production. The API now runs a release's own venv,
but the restore and the other hand-run scripts still use the checkout's, and a restore is no time to find a package gone.

Removing the coupling costs **0.20 s** and **~4 MiB** a worktree: uv hardlinks
out of `~/.cache/uv`, so `du`'s ~313 MiB is misleading. That holds only while
the cache and `.worktrees/` share a filesystem. Root-disk GC (#326):
[TIMERS.md](TIMERS.md) → Disk GC and headroom sensor.

Secondary benefit: a worktree venv resolves from **that branch's** `uv.lock`, so
a branch that adds a dependency is tested against the dependencies it declares.
The skill's caution that "a freshly resolved environment can silently collect
fewer tests" targets ad-hoc `uv venv` + install, not a deterministic `uv sync`
from a committed lockfile.

**The knob is machine-local.** `.skills/worktree_venv` is gitignored and must
stay uncommitted: it describes this VM, not the repo, and a clone elsewhere is
right to take the `link` default. Nothing in git notices if it disappears, so
`tests/unit/test_worktree_venv_knob.py` asserts it on this host, by name, and
skips everywhere else.

## Health endpoint

`GET /api/v2/health` is open (no `X-API-Key`) and is the readiness check for
every deploy and restart:

- `/api/v2/health` → `{"status": "ok"|"degraded", "api_version": "2", "database": "ok"|"error"|"unconfigured", "libpostal": "ok"|"unavailable", "revision": "<build>"}`; HTTP 503 when degraded (libpostal state does NOT affect HTTP status). `revision` is the `REVISION` file at the root of the running code, read at start: `dev` without one, `unknown` if it is empty (#485)

```bash
curl -s http://localhost:8000/api/v2/health | jq .
```

## Port map

| Port | Owner | Notes |
|---|---|---|
| 8000 | systemd production service (`/srv/address-validator/live`) | Never start uvicorn here by hand |
| 8001 | dev server (active worktree) | Reachable at `https://address-validator.exe.xyz:8001/` |
| 4400 | libpostal sidecar | `pelias/libpostal-service` Docker, `deploy/libpostal.service` |
| 3900 | brainstorming visual companion | On demand only; launch per [SKILLS.md](SKILLS.md#visual-companion) |

The exe.dev proxy forwards **only ports 3000–9999**, so anything a browser must
reach binds inside that range. Claiming a port already listed here collides
silently in at least one case — the companion falls back to a random 49152+
port and still reports success — so add new entries here rather than picking
an unrecorded number.

## Host memory

Moved to [HOST-MEMORY.md](HOST-MEMORY.md): the memory defences and how to verify
them, what to lose in order, and the SocratiCode launch pins.

## OS security updates

Moved to [PATCHING.md](PATCHING.md): the weekly run and its knob, needrestart's
list mode, and `gh` from GitHub's apt repo.

## Journal

Persistent since #241, capped at 512M. Why, the PII note and what could undo it:
[LOGGING.md](LOGGING.md#journal-retention--persistent-capped-at-512m). From the
main checkout, under the owner's approval and outside the knob's quiet ranges:

```bash
sudo install -m 644 deploy/journald.conf.d/address-validator.conf /etc/systemd/journald.conf.d/
sudo systemctl unmask systemd-journal-flush.service
sudo systemctl restart systemd-journald          # reads the cap; services' streams survive (fd store)
sudo systemctl start systemd-journal-flush.service   # journalctl --flush: /run -> /var

# Verify: the unit is active, the file is on disk and grows, usage is under the cap
systemctl is-active systemd-journal-flush        # active
ls -l /var/log/journal/$(cat /etc/machine-id)/system.journal; ls -A /run/log/journal/*/   # /run empty
journalctl -b -u systemd-journald | grep 'System Journal'   # "... max 512.0M ..."
journalctl --disk-usage
```

A reboot proves itself only afterwards: `journalctl --list-boots` shows more than
one boot, and `journalctl -b -1 -n 5` ends in `Journal stopped`.
`tests/unit/test_journald_config.py` pins the drop-in, and on the host the
installed copy, the live `conf.d` chain and the unmasked flush.

## Server lifecycle

| After… | Do this |
|---|---|
| Code, unit or dependency change | Merge, then [deploy](#deploying) |
| Env var change | Edit `/etc/address-validator/.env`, then `sudo systemctl restart address-validator` (the same release) |
| New worktree created | Kill any dev server on 8001 (`pgrep -f "\.worktrees/.*uvicorn" \| xargs -r kill`), then start from new worktree using the dev-server command below (add `--reload`) |
| Dev/test iteration | Dev server on 8001 with `--reload` auto-picks up changes |
| Agent-driven smoke check | Dev-server command below, minus `--reload` — the watcher process leaks if the agent shell exits before cleanup |
| Worktree finished | `bash skills-vendor/gregoryfoster-skills/skills/using-git-worktrees/scripts/worktree-destroy.sh <branch>` — never `git worktree remove` by hand |
| Stale process suspected | `pgrep -af "\.worktrees/.*uvicorn"` lists zombies; kill all PIDs not matching `systemctl show address-validator -p MainPID` |

Dev-server command (from the worktree root). `PYTHONPATH=src` is mandatory —
the project is not installed into `.venv/`, and `--log-config`'s `"()"` factory
is resolved by `dictConfig` before uvicorn imports the app, so a missing
PYTHONPATH fails at boot with `Unable to configure formatter 'json'`. Always
pass `--log-config`, or uvicorn's own lines revert to plain text alongside the
JSON app records:

```bash
PYTHONPATH=src uv run uvicorn address_validator.main:app --host 0.0.0.0 --port 8001 --reload \
  --log-config src/address_validator/core/log_config.json
```

## Worktree conventions

**Worktree path convention — `.worktrees/<branch-slug>/` only.** Always create worktrees via `bash skills-vendor/gregoryfoster-skills/skills/using-git-worktrees/scripts/worktree-create.sh [--new] <branch>` (resolves to `<repo>/.worktrees/`). Never create sibling-directory worktrees (`../address-validator-<n>/`) or hand-roll paths — these are invisible to `worktree-destroy.sh` and the source of leaked dev-server zombies. Always destroy via `worktree-destroy.sh <branch>`; never run `git worktree remove` by hand.

**Destroy flags.** `worktree-destroy.sh` finds the worktree **by branch** via the git registry, so any directory layout resolves — including the harness's `.claude/worktrees/agent-<id>/`, where branch and directory leaf differ. Preview any destroy with `--dry-run`: it prints the resolved path, base ref, merge verdict, lock state and removal command, exits with the code the real run would return, and changes nothing. `--unlock` is for one case only — a destroy that actually *reports* a held lock, meaning the owning agent is still running or died without releasing; check which before overriding, and note `--force` is not the remedy (git wants `-f -f` for a lock). The script also refuses to destroy the worktree it is being run from, so `cd` to the main checkout first.

**`--force` discards uncommitted work; a routine destroy never needs it.** git won't remove a worktree with checked-out submodules (what the doctor leaves) unless forced, so the script forces it itself, but only after finding no uncommitted changes, unpushed submodule commits or submodule stashes (gregoryfoster/skills#763). Otherwise it exits 2 and lists them: commit, push or revert those first. `--force` skips that check, so pass it only to throw the listed work away on purpose. The Claude Code harness creates its own worktrees at `.claude/worktrees/` when an Agent runs with `isolation: "worktree"` — that is harness-owned state and outside this convention; leave it alone.

## Merge mode: `pr` (#426)

`.skills/merge_mode` is `pr`: work reaches `main` only through a PR merged on GitHub, never a local merge here. Skills read it from the primary checkout, so a worktree reads `direct` until the knob's merge is pulled; `tests/unit/test_merge_mode_knob.py` pins it. Procedure: `skills/shipping-work/references/pr-mode.md`. Host specifics:

- **PR pass** ("ship it" on the branch): `scripts/pre-ship.sh` on the final SHA (it runs the integration tier too), then CI. Edit a PR body with `gh api -X PATCH repos/CannObserv/address-validator/pulls/<n> -F body=@<file>`, then read it back; below v2.78.0, `gh pr edit` silently no-ops ([PATCHING.md](PATCHING.md#github-cli)).
- **Gate attestation** (#427): `.skills/attest-local-gate` is `on`, so `push.sh` refuses an unclean or failing tree and posts `gate/local` = `success` on the pushed head. `gh` has no login here: export `GH_TOKEN` first, or it prints `ATTESTATION NOT POSTED`. It is evidence, never a required check, and never posted by hand.
- **CI** (#470, `ci.yml`): `gate` (pre-commit, vitest and the admin announcement guard, #521) always; `test` (Postgres, full suite) skips on an attested head, else always runs (merge commits, bot/fork PRs, dispatch, daily schedule). It starts Postgres with `scripts/ci_service.sh`, which tries a second registry when the first refuses the pull (#508); a failed start names each registry's answer, and the remedy is a re-run of the failed job. Once Postgres has started, a `test` job that fails, times out or is cancelled ends with its log, which names any lock waited on for over 1 s (#528). Host-only tests skip on the runner, so green never vouches for them. Guards: `tests/ci/test_gate_workflow.py`, `test_ci_attestation.py`. Full run on a branch: `gh workflow run ci.yml --ref <branch>`.
- **Merge**: `.skills/pr_merge` is `on-green` (#470): the PR pass merges once CI is green. Merge commit only. Ruleset `27848845` on `main` refuses direct pushes, force pushes and deletion, with no bypass, and allows only the `merge` method.
- **Post-merge pass** ("ship it" again): `git switch main && git pull --ff-only` in the main checkout, which changes nothing in production. Then it offers a deploy (`.skills/deploy_command`): export `GH_TOKEN`, check the clock ([Deploying](#deploying)), and run it only on the owner's yes. Then `worktree-destroy.sh <branch>`.
- **`Refs #<n>`, not `Closes`,** for an issue about what production runs: the post-merge pass closes it once the deploy exits 0.
- **Skills refresh hook**: on `main` in the main checkout, opens or updates one `skills/submodule-refresh` PR per UTC day instead of pushing; someone merges it. Worktree sessions never refresh.
- **`context-cadence.yml`** renders per mode: after any knob change, re-run `install-cadence.sh` and land the diff in its own PR (`doc-check.sh` flags it). In `pr` mode each run appends to one standing `context/weekly-measurement` PR and approves its held CI (`start-checks`); someone merges it. It needs Settings → Actions → General → "Allow GitHub Actions to create and approve pull requests" (owner-only; the PAT gets 403), or the run fails with its row left on the branch. A `pr` run dispatched on any branch but `main` stops before measuring (gregoryfoster/skills#683).

## Scheduled timers

Every timer's schedule, alerting and journal queries: [TIMERS.md](TIMERS.md).

The nightly Postgres backup, its provisioning, restore and drill: [RECOVERY.md](RECOVERY.md) (#240).

## Database maintenance scripts

**NEVER** source `/etc/address-validator/.env` before `uv run pytest`. That file sets `VALIDATION_CACHE_DSN` to the production database; the audit middleware writes real rows on every `TestClient` request. For one-off scripts only:

```bash
# Parse the env file, never source it (#388): sourcing runs it as shell code.
# load_env reads plain KEY=value lines and exports them for the child python.
# It is lifted in place from the vendored pre-ship.sh header, the one copy.
# Run it in the same shell call as the commands below.
RECIPE=skills-vendor/gregoryfoster-skills/skills/shipping-work/scripts/pre-ship.sh
eval "$(sed -n 's/^#   //; /^load_env() [{]/,/^[}]/p' "$RECIPE")"
load_env /etc/address-validator/.env
# PYTHONPATH=src is required for every command below — the package is not
# installed editable, so `address_validator` is only importable from src/.
export PYTHONPATH=src

# Backfill audit_log rows missing structured fields
uv run python scripts/db/backfill_audit_log.py

# Backfill pattern_key column (dry-run by default; add --apply)
uv run python scripts/db/backfill_pattern_key.py

# Backfill audit_log.raw_input from query_patterns (dry-run by default; add --apply)
# One-off after the #147 deploy; rows whose query_patterns parent was already swept stay NULL
uv run python scripts/db/backfill_audit_raw_input.py

# (Removed in #151) The one-off NULL-canonical_key cleanup script has been retired;
# migration 018 makes query_patterns.canonical_key NOT NULL, so the rows can no longer exist.

# Stamp pre-#145 validated_addresses rows with the current pipeline version
# (dry-run by default; add --apply). One-off after the #145 deploy — unstamped
# NULL rows mismatch every lookup and lazily re-validate (hit-rate cliff).
# Must run with the same CUSTOM_MODEL_PATH the service uses.
uv run python scripts/db/backfill_pipeline_version.py --apply

# The archive commands below need the IP HMAC key and exit 1 without (#233).
# It is a root-only file, never an env var (#352): the unit's LoadCredential=,
# or --key-file through a pipe (argv shows /dev/fd/N; runs as you, not root).
# AUDIT_IP_HMAC_KEY_ID still comes from .env.
K=/etc/address-validator/audit-ip-hmac.key

# Archive audit log to GCS + delete archived rows. Exits if AUDIT_ARCHIVE_BUCKET
# is unset; --skip-upload deletes without archiving, deliberately.
uv run python infra/archive_audit.py --key-file <(sudo cat $K)

# Backfill daily rollup aggregates (all complete UTC days, never today)
uv run python infra/archive_audit.py --key-file <(sudo cat $K) --backfill

# Validate the key without printing it; hash a known IP (prompted off-screen).
# Lookup, rotation and crypto-shredding: infra/audit_ip_hmac.py docstring.
uv run python infra/audit_ip_hmac.py --key-file <(sudo cat $K) --check
# --check through the unit's LoadCredential= path: the systemd-run in that docstring
uv run python infra/audit_ip_hmac.py --key-file <(sudo cat $K)

# One-off, at the #233 deploy: rewrite pre-#233 raw-IP blobs in place
# (dry-run by default; add --apply). A rerun skips rewritten files.
uv run python infra/rehash_archive_ips.py --key-file <(sudo cat $K)
```

## Env file locations

| File | Contents | Loaded by |
|---|---|---|
| `/etc/address-validator/.env` | Production secrets — `API_KEY`, DSN, provider creds, `CUSTOM_MODEL_PATH` (relative to the release), `NOTIFIER_*` (unit-failure dispatch, [TIMERS.md](TIMERS.md)) | systemd `EnvironmentFile=` (required) |
| `/etc/address-validator/*.key` | Keys no environment may hold (root, 0600): `audit-ip-hmac.key` (archive IP HMAC, #352), `status-checkin.key` (liveness, backup and drift check-ins, [TIMERS.md](TIMERS.md)); also `backup-gcs.json`, the backup's create-only GCS key ([RECOVERY.md](RECOVERY.md)) | systemd `LoadCredential=` on each unit that uses it; by hand, `--key-file <(sudo cat …)` |
| `/etc/address-validator/github-token` | A copy of the repo `.env`'s `GH_TOKEN` (root, 0400), for the drift check alone. Rotate both together ([TIMERS.md](TIMERS.md)) | systemd `LoadCredential=` on `address-validator-drift` |
| `/home/exedev/address-validator/.env` | Dev/agent secrets — `GH_TOKEN*` PATs (`GH_TOKEN` also answers the deploy's CI gate); `ANTHROPIC_API_KEY` for `curating-context`'s exact `count_tokens` run. A worktree has no `.env`: `export ANTHROPIC_API_KEY=$(grep '^ANTHROPIC_API_KEY=' /home/exedev/address-validator/.env \| cut -d= -f2-)` first | Manual only; no unit loads it (#388) |

### CORS

`ALLOWED_ORIGINS` (optional, GH #35) — comma-separated browser origins granted
cross-origin access (e.g. `https://app.example.com,https://admin.example.com`),
or `*` for any origin. Unset (the default) emits no
`Access-Control-Allow-Origin` header at all: server-to-server clients (curl,
SDKs) are unaffected, browsers are denied cross-origin access. Set it in
`/etc/address-validator/.env` and restart the service.
