# Deployment

## Common operations

```bash
# Restart after code change
sudo systemctl restart address-validator

# Tail logs (structured JSON, one object per line — see docs/LOGGING.md)
journalctl -u address-validator -f

# Tail logs, pretty-printed / filtered by request
journalctl -u address-validator -f -o cat | jq -c '{t:.timestamp, l:.level, rid:.request_id, m:.message}'
journalctl -u address-validator -o cat | jq 'select(.request_id == "<ULID>")'

# Re-install systemd unit after infra/address-validator.service changes
# NOTE: this alone does NOT establish the memory reservation — the unit's
# MemoryLow= is inert without the system.slice drop-in (see docs/HOST-MEMORY.md).
sudo infra/install-units.sh address-validator.service

# Install/enable libpostal sidecar
sudo infra/install-units.sh libpostal.service && sudo systemctl enable --now libpostal

# Install pre-commit hooks (ruff + Tailwind CSS build)
uv run pre-commit install

# Install the needrestart drop-in (apt's hook lists restarts, never performs them)
sudo install -m 644 infra/needrestart.conf.d/address-validator.conf /etc/needrestart/conf.d/

# Install the third-party apt pins (NodeSource, Tailscale scoped to their packages)
sudo install -m 644 infra/apt-preferences.d/address-validator /etc/apt/preferences.d/

# Install the journald drop-in (persistent, 512M cap; see "Journal" below)
sudo install -m 644 infra/journald.conf.d/address-validator.conf /etc/systemd/journald.conf.d/
```

### Unit file and code must move together

`ExecStart` passes `--log-config src/address_validator/core/log_config.json`
(GH #185), so the unit file and the working tree are coupled. A mismatch is a
**boot crash**, not degraded logging — uvicorn dies with
`ValueError: Unable to configure formatter 'json'` before binding the port, and
`Restart=on-failure` turns that into a crashloop.

| Direction | Order |
|---|---|
| Deploy | merge to `main` → `git pull` in the main checkout → **`uv sync`** → `sudo infra/install-units.sh <unit>` (copy + `daemon-reload`) → `restart` |
| Rollback | revert the code **and** the unit together, then `uv sync` → `daemon-reload` → `restart` |

Three ways to break it: installing the new unit before the merge lands (config
file absent), reverting the code while the installed unit still passes the
flag, or — the one that actually bit on the #185 deploy — **skipping `uv sync`
when the branch added a dependency**.

`uv sync` is not optional on any deploy that touches `pyproject.toml`. The
service runs `/home/exedev/address-validator/.venv/bin/uvicorn` from the main
checkout, so a package missing there surfaces as the same
`Unable to configure formatter 'json'` crashloop — the traceback's real cause
is `ModuleNotFoundError` several frames up, which is easy to miss.

**Since GH #201 this step carries more weight, not less.** Under the old `link`
default, a worktree that ran `uv add` wrote the package straight into
production's venv, so a deploy that then skipped `uv sync` still booted — the
shared venv was accidentally masking the #185 trap. Only for that route: a
branch that hand-edited `pyproject.toml` installed nothing either way, which is
why #185 happened at all. With `worktree_venv=none` **no** worktree action
reaches production's venv, so **the deploy-time `uv sync` is now the only thing
that puts a new dependency there** — the masking is gone along with the hazard.
Removing the shared-venv coupling and sharpening this step are the same change;
the deploy checklist above is what covers it.

**Every worktree provisions its own venv.** This box sets
`.skills/worktree_venv=none` (read by `worktree-create.sh` from the primary
checkout), so no worktree gets a `.venv` symlink and none can reach the venv the
port-8000 service runs from. After creating a worktree — by the script or any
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
and no working hooks**: `/reviewing-code-python-fastapi`, `/using-git-worktrees`
and the rest cannot resolve their `scripts/` directory, and there is no
`~/.claude/skills` on this box to fall back to.

`.skills/doctor.sh` is installed as a **real file, never a symlink**, precisely
so it still runs in that state. It initializes the submodules and heals all 38:

```
doctor: dangling symlinks detected — initializing submodules...
```

Cost: **~2 s** and ~6.6 MiB per worktree (two shallow submodule clones).

Two consequences worth knowing:

- **It self-heals on the main paths.** The Phase 1 preflight of every
  `reviewing-*` / `shipping-*` skill invokes the doctor, so a worktree that
  reaches a review or a ship repairs itself. The gap this bootstrap closes is
  only the window *before* that first preflight — where the visible symptom is
  `tests/unit/test_socraticode_prefetch_sync.py` failing on a dangling hook.
  Those two failures are a **canary, not noise**: they mean the vendored skills
  in that worktree are unreachable too.
- **It makes `--force` mandatory on destroy.** Initialized submodules are what
  `git worktree remove` refuses to act on, so use
  `worktree-destroy.sh <branch> --force` afterwards — already the norm for any
  worktree that has been through a review.

### Why `none` and not `link` (GH #201 — settled, do not re-litigate)

`link` shares **one mutable environment** between every worktree and production.
Measured on this VM (uv 0.10.4), what each uv verb does to that shared venv when
run from a worktree:

| Command in a worktree | Effect on the production venv under `link` |
|---|---|
| `uv run pytest` / `uv run --group dev …` | no prune, no mutation |
| `uv add <pkg>` | installs into it — additive, recoverable |
| `uv sync` | **prunes** any package absent from the branch's lockfile |

That last row is the whole hazard, and it is unrecoverable by restart: it
uninstalls packages from the venv a live uvicorn imports from, producing an
immediate `ModuleNotFoundError` crashloop. Under `link` the only thing preventing
it is a reader remembering this page.

The cost of removing that coupling is negligible — measured, not estimated:

| | |
|---|---|
| `uv sync` in a fresh worktree | **0.20 s** (warm shared `~/.cache/uv`) |
| Disk per worktree venv | **~4 MiB real** |

`du` reports ~313 MiB for a worktree venv and is misleading: uv hardlinks out of
`~/.cache/uv`, so the `df` delta across a full sync is ~4.6 MiB. Against the
30G root that is noise. Root-disk GC (the canonical disk GC, #326): [TIMERS.md](TIMERS.md) → Disk GC and headroom sensor.

That figure has a precondition: hardlinks require the cache and the worktree to
sit on **one filesystem**. Both are under `/` here. Move `~/.cache/uv`, or put
`.worktrees/` on a separate mount, and uv silently falls back to copying — at
which point the real cost per worktree is the full ~313 MiB and this tradeoff
is worth re-measuring rather than re-reading.

Two properties of this repo make `link` less dangerous than the
`using-git-worktrees` skill's worst case, and neither changes the verdict:
`infra/address-validator.service` invokes **no `uv`** (its `ExecStart` is
`.venv/bin/uvicorn` directly, and there is no `ExecStartPre=uv sync`), so the
service never rewrites the venv under a worktree; and `pyproject.toml` declares
no `[build-system]`, so `address_validator` is never installed into `.venv` and
`uv run` has nothing to reinstall. These cut the hazard's *frequency*, not its
*severity*.

Secondary benefit: a worktree venv resolves from **that branch's** `uv.lock`, so
a branch that adds a dependency is tested against the dependencies it declares.
The skill's caution that "a freshly resolved environment can silently collect
fewer tests" targets ad-hoc `uv venv` + install, not a deterministic `uv sync`
from a committed lockfile.

**The knob is machine-local.** `.skills/worktree_venv` is gitignored and must
stay uncommitted — it encodes "this checkout is a live service's
`WorkingDirectory=`", a property of this VM, not of the repo. A clone elsewhere
gets the `link` default, which is correct there.

Because it is untracked, nothing in git notices if it disappears — and what it
re-enables is silent until production falls over. `tests/unit/test_worktree_venv_knob.py`
is the notice: it compares the primary checkout against the unit's
`WorkingDirectory=` and asserts the knob reads `none` only on the box where the
hazard exists, skipping on every other clone and in CI.

If the service is crashlooping after a deploy, run
`journalctl -u address-validator -n 50` and read the **whole** traceback, not
just the final `ValueError`.

A crashloop stops after 10 starts in 600s (manual restarts count): the unit
stays `failed` and alerts once ([TIMERS.md](TIMERS.md), #248). After fixing
the cause: `sudo systemctl reset-failed address-validator && sudo systemctl start address-validator`.

### Health endpoint

`GET /api/v2/health` is open (no `X-API-Key`) and is the readiness check for
every restart above:

- `/api/v2/health` → `{"status": "ok"|"degraded", "api_version": "2", "database": "ok"|"error"|"unconfigured", "libpostal": "ok"|"unavailable"}`; HTTP 503 when degraded (libpostal state does NOT affect HTTP status)

```bash
curl -s http://localhost:8000/api/v2/health | jq .
```

## Port map

| Port | Owner | Notes |
|---|---|---|
| 8000 | systemd production service (main worktree) | Never start uvicorn here by hand |
| 8001 | dev server (active worktree) | Reachable at `https://address-validator.exe.xyz:8001/` |
| 4400 | libpostal sidecar | `pelias/libpostal-service` Docker, `infra/libpostal.service` |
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

The image masks the apt timers. Patching is a weekly run, Thursdays 18:00–21:00
UTC, under the vendored `patching-hosts` skill (GH #311); its knob
`.skills/patching-hosts` holds the window, datastore, callers, exceptions and the
recovery check (`infra/patching_recovery_check.py`), pinned by
`tests/unit/test_patching_knob.py`.

apt's needrestart hook runs `needrestart -m u`, which Ubuntu turns into *automatic*
restarts unless `$nrconf{restart}` is set. `infra/needrestart.conf.d/address-validator.conf`
sets `'l'`, so an apply only lists what needs restarting and the restarts happen
in a window, under the owner's approval.

- Prove it loads: `sudo needrestart -m u -b -r l` prints `Disabling Ubuntu mode,
  explicit restart mode configured`. That line tests the file's key, not `-r`,
  and `-r l` keeps the proof itself from restarting anything.
- Belt and braces on every apply: `sudo NEEDRESTART_MODE=l choom -n 0 -- unattended-upgrade -v`.
- Maintainer scripts are out of its reach: `postgresql-16` restarts the cluster,
  and `containerd` may restart itself. Hold them as separate steps.
- `tests/unit/test_needrestart_config.py` evaluates the file as Perl, and on the
  host pins the installed copy and the live `conf.d` chain.

## Journal

Persistent since #241, capped at 512M. Why, the PII note and what could undo it:
[LOGGING.md](LOGGING.md#journal-retention--persistent-capped-at-512m). From the
main checkout, under the owner's approval and outside the knob's quiet ranges:

```bash
sudo install -m 644 infra/journald.conf.d/address-validator.conf /etc/systemd/journald.conf.d/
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
| Code change (no env/service) | `sudo systemctl restart address-validator` |
| Env var change | Edit `/etc/address-validator/.env`, then restart |
| Service unit change | `sudo infra/install-units.sh address-validator.service && sudo systemctl restart address-validator` (main checkout only — the script refuses a worktree) |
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

**Worktrees that have had `.skills/doctor.sh` run in them need `worktree-destroy.sh <branch> --force`.** The doctor heals dangling vendor symlinks by running `git submodule update --init`, and git refuses to remove a worktree containing checked-out submodules (`fatal: working trees containing submodules cannot be moved or removed`). The `/reviewing-code-python-fastapi` preflight invokes the doctor automatically, so any worktree that has been through a code review is in this state. Note `--force` also bypasses git's dirty-tree check — commit or stash first. The Claude Code harness creates its own worktrees at `.claude/worktrees/` when an Agent runs with `isolation: "worktree"` — that is harness-owned state and outside this convention; leave it alone.

## Merge mode: `pr` (#426)

`.skills/merge_mode` is `pr`: work reaches `main` only through a PR merged on GitHub, never a local merge here. Skills read it from the primary checkout, so a worktree reads `direct` until the knob's merge is pulled; `tests/unit/test_merge_mode_knob.py` pins it. Procedure: `skills/shipping-work/references/pr-mode.md`. Host specifics:

- **PR pass** ("ship it" on the branch): `scripts/pre-ship.sh` on the final SHA (it runs the integration tier too), then CI. Edit a PR body with `gh api -X PATCH repos/CannObserv/address-validator/pulls/<n> -F body=@<file>`, then read it back; the PAT's `gh pr edit` silently no-ops.
- **Gate attestation** (#427): `.skills/attest-local-gate` is `on`, so `push.sh` refuses an unclean or failing tree and posts `gate/local` = `success` on the pushed head. `gh` has no login here: export `GH_TOKEN` first, or it prints `ATTESTATION NOT POSTED`. It is evidence, never a required check, and never posted by hand.
- **CI** (#470, `.github/workflows/ci.yml`): `gate` (pre-commit `--all-files` + vitest) always; `test` (Postgres, full suite, 80% floor) skips on an attested head, runs for every merge commit on `main`, bot/fork PRs, dispatch and the daily schedule. Guards: `tests/ci/test_gate_workflow.py`, `tests/ci/test_ci_attestation.py`. Runner skips the host-only tests (hostname / `/etc` / venv-gated), so a green run never vouches for them. The PAT can't dispatch it (403).
- **Merge**: on GitHub, the owner's call. Merge commit today. Ruleset `27848845` on `main` refuses direct pushes, force pushes and deletion, with no bypass, and allows only the `merge` method.
- **Post-merge pass** ("ship it" again): `git switch main && git pull --ff-only` in the main checkout. **The pull is the deploy**: the unit, infra oneshots and the API all run from this checkout. Then the [Deploy row](#unit-file-and-code-must-move-together) as needed (restart outside `.skills/patching-hosts`' `quiet` ranges; re-read `date -u` first), then `worktree-destroy.sh <branch> --force`.
- **Skills refresh hook**: on `main` in the main checkout, opens or updates one `skills/submodule-refresh` PR per UTC day instead of pushing; someone merges it. Worktree sessions never refresh.
- **`context-cadence.yml`** renders per mode: after any knob change, re-run `install-cadence.sh` and land the diff in its own PR (`doc-check.sh` flags it). In `pr` mode each run appends to one standing `context/weekly-measurement` PR; someone merges it. It needs Settings → Actions → General → "Allow GitHub Actions to create and approve pull requests" (owner-only; the PAT gets 403), or the run fails with its row left on the branch. A `pr` run dispatched on any branch but `main` stops before measuring (gregoryfoster/skills#683).

## Scheduled timers

Unit install (`infra/install-units.sh`), every timer's schedule, alerting and journal queries: [TIMERS.md](TIMERS.md).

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
| `/etc/address-validator/.env` | Production secrets — `API_KEY`, DSN, provider creds, `CUSTOM_MODEL_PATH`, `NOTIFIER_*` (unit-failure dispatch, [TIMERS.md](TIMERS.md)) | systemd `EnvironmentFile=` (required) |
| `/etc/address-validator/*.key` | Keys no environment may hold (root, 0600): `audit-ip-hmac.key` (archive IP HMAC, #352), `status-checkin.key` (liveness and backup check-ins, [TIMERS.md](TIMERS.md)); also `backup-gcs.json`, the backup's create-only GCS key ([RECOVERY.md](RECOVERY.md)) | systemd `LoadCredential=` on the one unit that uses each; by hand, `--key-file <(sudo cat …)` |
| `/home/exedev/address-validator/.env` | Dev/agent secrets — `GH_TOKEN*` PATs; `ANTHROPIC_API_KEY` for `curating-context`'s exact `count_tokens` run. A worktree has no `.env`: `export ANTHROPIC_API_KEY=$(grep '^ANTHROPIC_API_KEY=' /home/exedev/address-validator/.env \| cut -d= -f2-)` first | Manual only; no unit loads it (#388) |

### CORS

`ALLOWED_ORIGINS` (optional, GH #35) — comma-separated browser origins granted
cross-origin access (e.g. `https://app.example.com,https://admin.example.com`),
or `*` for any origin. Unset (the default) emits no
`Access-Control-Allow-Origin` header at all: server-to-server clients (curl,
SDKs) are unaffected, browsers are denied cross-origin access. Set it in
`/etc/address-validator/.env` and restart the service.
