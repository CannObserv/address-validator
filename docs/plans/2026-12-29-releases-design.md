---
title: address-validator runs releases, not its checkout
date: 2026-12-29
status: approved by the owner 2026-12-29 (#485), with decision 5 changed
---

# address-validator on releases

**Issue:** #485 · **Epic:** #272 · **Checked against:** `origin/main` `ef9fb535`, gregoryfoster/skills@c6e4cb88 (core 4, harness 3, drift 5)

Every unit runs the development checkout, so production is whatever that checkout holds at the next restart, and nothing reports a merge that was never deployed. This note moves the units onto root-owned releases under `/srv/address-validator`, built by the cohort's deploy core. The core's behaviour is in deploying-releases' `references/hook-contract.md`; this note records what is particular to this repo.

- `[measured]`: run or read on this host on 2026-12-29.
- `[traced]`: read in the code, not run.

Inputs: #485 and its comments, the [coordinator's brief](https://github.com/CannObserv/address-validator/issues/485#issuecomment-8197942249), and the [corrections to it](https://github.com/CannObserv/address-validator/issues/485#issuecomment-8199137483).

## Decisions to approve

Approving this note approves the design only. The `.env` edit, the cutover and each enable are asked for again, in the host's session.

| # | Question | Recommendation |
|---|---|---|
| 1 | Where do migrations run? | In the deploy, before the switch, through a oneshot unit. The startup upgrade stays, for dev and tests. Both skip a database that is ahead of the code. Migrations become **expand-only** |
| 2 | Where do units live? | `deploy/`, with the host configs. Scripts stay in `infra/` |
| 3 | Unit names | Prefix the five the core would skip ([table](#units)) |
| 4 | Health contract | `/api/v2/health` gains `revision`, on an open route. Anyone could then see which commit is running. The repo is public, so they could read that commit too |
| 5 | GitHub access | Tokens for both the deploy gate and the drift check. The drift check reuses the existing `GH_TOKEN` (owner, 2026-12-29) |
| 6 | The two root patching units | Run them from the release. A skills bump alone does not count as a merge waiting to be deployed |
| 7 | Start limits | Keep 10 starts in 600 s |
| 8 | Backup sandbox | Drop `ProtectControlGroups=`, which the skill's unit test refuses |
| 9 | Branch-switch proof | Replace it with checks that never change the main checkout's branch |
| 10 | `infra/install-units.sh` | Delete it, with its test, hook and docs |
| 11 | Order of work | Six PRs; the third is merged by hand, at the start of the cutover |

### Why, where it isn't obvious

**1. Migrations.** `init_engine()` upgrades the database at every start. On a database one revision ahead, Alembic raises `Can't locate revision identified by …`, and the app doesn't start [measured, in PR 2's test]. So after any release that migrates, both the automatic switch-back and a rollback would leave port 8000 down.
- "Ahead" means the database's revision is a higher number than the code's only head. This repo numbers its revisions `001`–`022`. Any other unknown revision is still an error, because it means the wrong database.
- **Expand-only:** a migration may add; it may not drop, rename or narrow anything the previous release still uses. Removal is a second migration, in a later release. The rule goes in `docs/SENSITIVE-AREAS.md`.
- A oneshot unit, not a hook that reads the DSN: systemd then parses `/etc/address-validator/.env` exactly as it does for the app, and the deploy script never holds the DSN.

**2. `deploy/`.** The skill's test requires everything in the units directory to be a unit or a listed host config, and `infra/` also holds scripts and Python modules. The scripts must not move: if the cutover fails, the old units start again from the checkout and name `infra/…` paths.

**5. Tokens.** GitHub allows 60 anonymous requests an hour per outbound address. The cohort's hosts share one address (`hook-contract.md`, "Asking GitHub"), so other machines can spend it. At 20:34 UTC all 60 were used [measured]. A deploy would have been refused, and an hourly drift check would have reported nothing until its monitor paged.
- **Deploy:** `CI_AUTH=token` reads `DEPLOY_GITHUB_TOKEN`, else `GH_TOKEN`, from the deploying shell, and refuses without one. No login shell here sets either [measured], so export `GH_TOKEN` from the repo's `.env` first, as for `gh`. That token can also write; a read-only `DEPLOY_GITHUB_TOKEN` is the narrower choice.
- **Drift check:** a copy of the same `GH_TOKEN`, at `/etc/address-validator/github-token` (`root`, 0400). It reads this repo's workflow runs and jobs [measured]. The recommendation was a new read-only token; the owner chose to reuse this one. It can also write to the repo, so only the drift unit gets it, as a credential. Rotating it means updating both copies.

**6. Patching units.** `patching-hosts-due` and `patching-hosts-report` run as root from a checkout that `exedev` can write. `git archive` leaves submodules empty, so `build_extra` adds the skill at the commit the release pins.
- The knob, `.skills/patching-hosts`, counts for the drift check. `skills-vendor/` does not: it was bumped on 6 of the last 7 days [measured], and each bump would page unless deployed within 8 hours.
- **The cost:** those two scripts can trail `main` until the next deploy. They only read and report. Patch runs themselves keep using the main checkout.

**7. Start limits.** #248 chose 600 s so that a slow start still reaches the limit. The skill's template says 300 s, but its test only requires that both are set.

**8. Backup sandbox.** The unit runs as a dynamic user with no capabilities, so it can't write to cgroups either way. The rest of the sandbox stays, and gets simpler: `ProtectHome=yes` replaces the `tmpfs` with the checkout bound back in.

## Inventory

| What | Found | Becomes |
|---|---|---|
| Units | 15 files in `infra/`, all identical to their installed copies [measured]. Also `patching-hosts-due` and `-report`, rendered by a skill | [Units](#units) |
| Env files | `/etc/address-validator/.env` for the API, `archive-age-check`, `audit-archive`, `cache-sweep` and `unit-failure@`. No unit reads the repo's `.env` | Unchanged. The migrate unit reads it too |
| Credentials | `backup-gcs.json` and `status-checkin.key` (backup), `status-checkin.key` (liveness), `audit-ip-hmac.key` (audit archive), `gcp-sa-key.json` (named in `.env`) | Unchanged: all are already in `/etc/address-validator` |
| Paths into the checkout | `CUSTOM_MODEL_PATH`, line 29 of `.env` [measured] | A relative path, `src/address_validator/custom_model/usaddr-custom.crfsuite`. It gives the same fingerprint, `37ea2e93ece3` [measured] |
| Paths written | None in the checkout. The backup and archive use private temporary directories; the probe uses `/run/libpostal-probe` | The probe's directory takes the new unit name |
| `ExecStartPre=` | Only `libpostal.service`, removing an old container | Unchanged: it is runtime |
| `uv` sources | PyPI, and `notifier-client` from a public git tag | Resolve in a release [measured] |
| Hand-run steps | Pull, `uv sync`, `install-units.sh`, restart. Also the scripts in `scripts/db/`, `restore_db.py`, `rehash_archive_ips.py`, `publish_notifier_template.py` and `usps_canary.sh` | The first four become `scripts/deploy.sh`. The scripts still run from the main checkout: a restore has to work before a first deploy |
| Checkout guards in `src/` | None | Nothing to delete |
| Host configs | 13 files, plus `libpostal.service`. All identical to their installed copies, `root` 0644, so the drift check can read them [measured] | `HOST_CONFIGS` |
| Oldest deployable commit | — | PR 3's merge. An older build has no unit on `/srv/address-validator/live`, so the core refuses it |

## Units

All move to `deploy/`, with `WorkingDirectory=/srv/address-validator/live`.

| Now | Becomes |
|---|---|
| `address-validator.service` | Same name |
| `address-validator-backup`, `-liveness` (service and timer) | Same names |
| `archive-age-check`, `audit-archive`, `cache-sweep`, `libpostal-probe` (service and timer) | `address-validator-<name>` |
| `unit-failure@.service` | `address-validator-unit-failure@.service`. The journal tag stays `unit-failure` |
| — | `address-validator-migrate@.service`, started only by the deploy |
| — | `address-validator-drift.service` and `.timer` (PR 5) |
| `libpostal.service` | A host unit, installed by hand. Only its `OnFailure=` changes |
| `patching-hosts-due`, `-report` | Re-rendered by their installers, through the `live` link |

- **Start through the resolved release.** `/bin/sh -c 'exec "$$(pwd -P)/.venv/bin/$$0" "$$@"' …`, with `PYTHONPATH` set the same way. Through the link, a process still draining after a switch would import the next release (gregoryfoster/skills#649).
- **The API starts with the `uvicorn` entry point, never `python -m uvicorn`.** `earlyoom` protects it by its process name [traced].
- **`SyslogIdentifier=%N`** on each wrapped unit, or its journal lines are tagged `sh`.
- **The shell probes** run as `/bin/bash infra/<name>.sh`.
- **`OnFailure=`** changes in every unit, and `After=audit-archive.service` in `archive-age-check`.
- **The patching probe can't follow the wrapper.** The knob gets two exceptions, one for the handler and one for `address-validator-*.service`. On a fake root, they cleared every finding the wrapper caused [measured].

## The app (PR 2)

- **`revision`** on `HealthResponseV2`, in the 200 and 503 answers: the contents of `REVISION`, `dev` without the file, `unknown` if it is empty. With it: `openapi.json`, the CHANGELOG and `docs/DEPLOYMENT.md`.
- **`db/schema_state.py`** exits 0 when the database is current or ahead, 3 when it is behind or empty, and 1 otherwise, an unset `VALIDATION_CACHE_DSN` included. `init_engine()` uses the same check: when the database is ahead, it logs a WARNING and starts.
- **`scripts/model/deploy.py`** loses `--restart` and `--smoke-test`. Before PR 2 it copied the model, restarted and marked the batch deployed; after the cutover that restart would load the old model. It becomes two steps: validate, copy and set the manifest's flag, which ships in the model's own commit; then, after the merge and deploy, mark the batch in the database. Marking refuses unless the model in the service's `WorkingDirectory` is the one named. The `train-model` skill's deploy step changes with it.

PR 2 is deployed the current way, before PR 3 merges. The cutover's way back needs it: the old units must answer with `revision` `dev`.

## Deploy hooks (PR 3)

| Setting | Value |
|---|---|
| `PROJECT`, `GITHUB_REPO` | `address-validator`, `CannObserv/address-validator` |
| `CI_JOBS` | `(gate attest test)`. All three ran on the last push to `main` [measured] |
| `CI_AUTH` | `token` |
| `SOURCE_DIRS` | `(src infra alembic)` |
| `IMPORT_MODULES` | Empty. The core imports with `python -I`, which can't find this app, since the project isn't installed in the venv [measured] |
| `REVISION_PROBE` | Adds `src` to the path, then prints the build as the app reads it |
| `ENABLE_NEW` | Empty until the drift monitor exists |
| `KEEP` | 5, plus the linked and the replaced release: seven at most, 2.6 GB at 364 MB each, against 14 GB free [measured] |

- **`build_extra`** adds the patching-hosts skill at the pinned commit.
- **`post_build_check`** imports the app and each Python script a unit runs, checks for a single Alembic head, and loads the custom model.
- **`pre_switch_check`** refuses when `CUSTOM_MODEL_PATH` is unset, absolute, or not in the release. A wrong path only logs a WARNING today, then changes the pipeline version, so every cached row misses and paid lookups follow. It never prints the value.
- **`migrate`** installs `address-validator-migrate@.service` from the release if it differs, then starts it for this build.
- **`verify`**, for `address-validator.service`: health is 200 with `status` and `database` both `ok` and the expected `revision`, and the new process logged no "using bundled model" WARNING. Libpostal's state doesn't count, as in the health route itself.
- **Every oneshot returns "no check".** Forcing a run would delete rows (`audit-archive`, `cache-sweep`) or fail a good deploy because the sidecar is down (`libpostal-probe`). The cutover runs the safe ones by hand; after that, `OnFailure=` and the monitors report them.

## D-table

The rows answer CannObserv/broker#22's questions.

| # | Question | Decision |
|---|---|---|
| D1 | Location and ownership | As the core. Service user `exedev`; a dedicated user is a follow-up |
| D2 | Atomicity and rollback | As the core. `KEEP=5` |
| D3 | Git source | As the core: only a commit on `origin/main` |
| D4 | Who deploys, and how | `scripts/deploy.sh` from the main checkout, as `exedev`. `.skills/deploy_command` is `setsid -w scripts/deploy.sh`, so a tool timeout can't stop a deploy halfway. **It lands after the cutover:** any ship can offer a deploy once it is there |
| D5 | Dependencies | `uv sync --locked`. No private index |
| D6 | Env and state | `/etc/address-validator` only. No path to move |
| D7 | Restarts | As the core. A deploy restarts the API, about 4 s. Keep deploys out of the patching knob's quiet ranges and patch window. The hooks don't enforce this, so an urgent fix isn't blocked |
| D8 | Guards | None to move. The new checks are in the hooks above |
| D9 | Build id and drift | `REVISION`, as `revision`. The drift check is PR 5 |
| D10 | Failure visibility | `address-validator-unit-failure@`, as today. A failed deploy is in `journalctl -t address-validator-deploy` |
| D11 | Dev services | No dev unit. The port 8001 server is still started by hand, from a worktree |
| D12 | Tests | The skill's contract, unit and harness tests, in `tests/deploy/`; the drift test in PR 5 |
| D13 | Packaging | The installed core. Both it and the harness go in ruff's `extend-exclude`; `deploy_hooks.sh` joins the shellcheck hook |
| D14 | Rollout | [The six PRs](#the-six-prs) |

## The six PRs

1. **This note,** the skills bump and the `deploying-releases` link. Stop for approval.
2. **The app.** Deployed the current way.
3. **The core, hooks, harness, units, knob and docs.** Merged by hand at the start of the cutover: `.skills/pr_merge` is `on-green`, so an ordinary ship would merge it early.
4. **`.skills/deploy_command`,** merged after the cutover. It is also the second build the rollback drill needs.
5. **The drift check,** first with no monitor, then the monitor, its key and the token, then the timer. It counts `src/*`, `alembic/*`, `alembic.ini`, `infra/*`, `deploy/*`, `scripts/deploy_drift.py` and `.skills/patching-hosts`.
6. **Cleanup** and follow-up issues.

**PR 3's tests:** the brief's list, plus the `earlyoom`, `journald`, `needrestart`, `socraticode` and liveness-unit tests. `.skills/worktree_venv` stays `none`. Its test will recognise this host by name, since the unit no longer runs the checkout.

**PR 3's docs:** the brief's list, plus `docs/PATCHING.md`. "A pull is the deploy" goes everywhere. AGENTS.md has 12 tokens spare and `docs/HOST-MEMORY.md` is 13 over its budget (estimates), so both need cuts first.

## Cutover

In the host's session, with the owner. The exact commands go on #485 first.

**When:** after the coordinator confirms that the 2026-12-30 03:00 UTC `audit-archive` run passed. Between 15:15 and 02:30 UTC, to stay clear of the quiet ranges. Finished before Tuesday 2027-01-05 12:00 UTC, when the patch run reads the knob from `main`.

1. **Record** health, the model fingerprint, the enabled units and the timers. Copy the installed units aside, the two patching units included. Run the backup.
2. **`.env` line 29** to the relative path, with an editor. Restart, and check that the fingerprint is unchanged. This works from the checkout too, so it needs no undoing.
3. **Merge PR 3** by hand. Wait for CI on `main`, then pull and `uv sync` in the main checkout.
4. **Create `/srv/address-validator`,** `root:root` 0755.
5. **`scripts/deploy.sh`.** It builds, migrates (nothing to do), switches, installs the units, and restarts and verifies the API. If that fails, it puts the old units back.
6. **Install `libpostal.service`** and reload systemd. No restart. Not before step 5 passes: a switch-back removes the handler it names.
7. **Swap the four renamed timers:** disable each old one, then enable its new one. The new ones wait for their next scheduled time [measured, on a throwaway timer].
8. **`scripts/deploy.sh --verify <build>`.**
9. **Run by hand** the liveness check, the libpostal probe, the archive-age check, the backup, and the failure handler, which sends one real notification. The other two delete rows, so they wait for 03:00 and 04:00 UTC.
10. **Prove the move** ([below](#proof)).
11. **Re-render the two patching units** through the `live` link, then `--check` each.
12. **Merge PR 4 and deploy it. Roll back** to PR 3's build, then forward again.
13. **Remove the nine old unit files.** The checkout's `infra/` scripts and `.venv` stay.

### Proof

In place of switching the main checkout's branch:
- `/proc/<pid>/cwd` is the release, and `/proc/<pid>/maps` names nothing under `/home/`;
- `revision` equals the build;
- no installed unit names `/home/exedev/address-validator`;
- the model fingerprint is the one from step 1.

### The way back

| Fails at | What happens |
|---|---|
| Steps 1–4 | Nothing has switched |
| Step 5, exit 1 | The core has put the old units back and checked them |
| Step 5, exit 4 | The API is down. Reinstall the copies from step 1, reload systemd, restart |
| Steps 6–10 | Nothing is put back automatically. Disable the new timers, reinstall the copies, enable the old timers, reload, restart |
| Steps 11–12 | The same, and reinstall the two patching units from their copies |
| After step 13 | Roll back to an earlier release |

**Giving up after step 3** also means reverting PR 3 on `main`, then pulling, before Tuesday 2027-01-05 12:00 UTC. Otherwise that day's patch run reads a knob naming paths that don't exist.

## Follow-ups to file

- A dedicated service user, with a sandbox for the API unit.
- One env file per unit: the cache sweep and the failure handler load every provider secret.
- `alembic.ini` names the production database as its default. A hand-run `alembic upgrade` with no DSN set would aim there.

## Not verified

- No deploy has run on this host, and no rewritten unit has been loaded by systemd.
- No repo in the cohort has yet seen an automatic switch-back in production.
