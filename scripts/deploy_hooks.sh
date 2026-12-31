# scripts/deploy_hooks.sh — this repo's half of its release deploy (#485).
#
# Sourced by scripts/deploy.sh, the deploying-releases core
# (gregoryfoster/skills#372), which is installed, never edited here. This file is
# the repo's own: its configuration, and its hooks. The contract, each hook's
# arguments and exit codes: deploying-releases' references/hook-contract.md. Why
# each value is what it is: docs/plans/2026-12-29-releases-design.md.
#
# A hook runs in a subshell with errexit on, from the directory the core names.
# Return non-zero to refuse (before the switch) or fail (after it). Only the six
# hook names may be functions here.
#
# The core sources this file: it reads every variable below (SC2034), and sets
# the ones a hook reads, such as $release and $UNIT_DIR (SC2154, SC2153).
# shellcheck shell=bash disable=SC2034,SC2154,SC2153

# --- configuration -------------------------------------------------------------

PROJECT=address-validator
GITHUB_REPO=CannObserv/address-validator
# The units and the host configs; the scripts they run stay in infra/.
UNITS_DIR=deploy

# Every job of the newest push run on main must pass, and at least these.
CI=github
CI_WORKFLOW=ci.yml
CI_JOBS=(gate attest test)
# The shell's DEPLOY_GITHUB_TOKEN, else GH_TOKEN. Anonymous requests share one
# hourly budget with every cohort host behind the same address.
CI_AUTH=token

SOURCE_DIRS=(src infra alembic)
# Empty: the core imports with `python -I`, which can't find this app, since the
# project isn't installed in its venv. post_build_check imports it instead.
IMPORT_MODULES=()
# The build as /api/v2/health reports it.
REVISION_PROBE='import sys; sys.path.insert(0, "src"); from address_validator.core.revision import REVISION; print(REVISION)'

# Installed by hand (docs/DEPLOYMENT.md), compared after every deploy.
HOST_CONFIGS=(
  "libpostal.service=/etc/systemd/system/libpostal.service"
  "60-address-validator-memory.conf=/etc/sysctl.d/60-address-validator-memory.conf"
  "system-slice-memory.conf=/etc/systemd/system/system.slice.d/10-memory-reservation.conf"
  "system-postgresql-slice-memory.conf=/etc/systemd/system/system-postgresql.slice.d/10-memory-reservation.conf"
  "postgresql-memory.conf=/etc/systemd/system/postgresql@16-main.service.d/10-memory-reservation.conf"
  "cannobserv-disk-gc-memory.conf=/etc/systemd/system/cannobserv-disk-gc.service.d/10-memory-cap.conf"
  "cannobserv-disk-headroom-memory.conf=/etc/systemd/system/cannobserv-disk-headroom.service.d/10-memory-cap.conf"
  "earlyoom.default=/etc/default/earlyoom"
  "journald.conf.d/address-validator.conf=/etc/systemd/journald.conf.d/address-validator.conf"
  "needrestart.conf.d/address-validator.conf=/etc/needrestart/conf.d/address-validator.conf"
  "apt-preferences.d/address-validator=/etc/apt/preferences.d/address-validator"
  "apt-preferences.d/github-cli=/etc/apt/preferences.d/github-cli"
  "apt-sources.d/github-cli.sources=/etc/apt/sources.list.d/github-cli.sources"
  "apt-keyrings/githubcli-archive-keyring.asc=/etc/apt/keyrings/githubcli-archive-keyring.asc"
)

# A new unit is installed and named; enabling it is the operator's decision.
ENABLE_NEW=()
# Besides the linked and the replaced release: seven at most, ~364 MB each.
KEEP=5

# --- hooks -------------------------------------------------------------------

# The patching-hosts skill at the commit this release pins, for the two root
# units that run it through live (docs/PATCHING.md). `git archive` leaves a
# submodule empty.
build_extra() {
  local vendor=skills-vendor/gregoryfoster-skills checkout pin
  checkout="$(git -C "$(dirname "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)"
  pin="$(git -C "$checkout" rev-parse "$sha:$vendor")"
  if ! git -C "$checkout/$vendor" cat-file -e "$pin^{commit}" 2>/dev/null; then
    note "$checkout/$vendor lacks $pin, which $build pins: run bash .skills/doctor.sh there, then deploy again"
    return 1
  fi
  mkdir -p "$release/$vendor"
  git -C "$checkout/$vendor" archive "$pin" skills/patching-hosts | tar -x -C "$release/$vendor"
}

# What the units will need from this release, before anything switches: the app
# and every script a unit runs import, Alembic has one head, and each custom
# model in the tree loads.
post_build_check() {
  local scripts
  scripts="$(grep -hoE 'python (infra|scripts)/[a-z_]+\.py' "$release/$UNITS_DIR/"*.service | sed -E 's#^python (infra|scripts)/##; s#\.py$##' | sort -u || :)"
  if [[ -z "$scripts" ]]; then
    note "no unit in $build runs a script in infra/ or scripts/, so this check no longer reads them"
    return 1
  fi
  # A fixed environment: what the deploying shell exports must not decide it.
  # shellcheck disable=SC2086  # one word per module
  env -u VALIDATION_CACHE_DSN -u CUSTOM_MODEL_PATH PYTHONPATH="$release/src:$release/infra:$release/scripts" \
    .venv/bin/python -B -c '
import importlib, pathlib, sys

for name in ("uvicorn", "address_validator.main", *sys.argv[1:]):
    importlib.import_module(name)

from address_validator.db.schema_state import code_head

code_head()

import pycrfsuite

for model in sorted(pathlib.Path("src/address_validator/custom_model").glob("*.crfsuite")):
    pycrfsuite.Tagger().open(str(model))
' $scripts >/dev/null
}

# CUSTOM_MODEL_PATH must name a model of the release being deployed. A wrong one
# only logs a WARNING, then serves the bundled model under a new pipeline
# version: every cached row misses, and paid lookups follow. Never prints the
# value: the file it comes from holds secrets.
pre_switch_check() { # <target>
  local env_file="${UNIT_DIR%/systemd/system}/address-validator/.env" value
  if [[ ! -r "$env_file" ]]; then
    note "cannot read $env_file, so CUSTOM_MODEL_PATH is unchecked"
    return 1
  fi
  # The last assignment wins, as systemd reads it; quotes and end spaces off.
  value="$(sed -n 's/^[[:space:]]*CUSTOM_MODEL_PATH=//p' "$env_file" | tail -n 1 |
    sed -E "s/[[:space:]]+\$//; s/^\"(.*)\"\$/\1/; s/^'(.*)'\$/\1/")"
  if [[ -z "$value" ]]; then
    note "CUSTOM_MODEL_PATH is not set in $env_file: the API would serve the bundled model"
    return 1
  fi
  if [[ ! "$value" =~ ^src/address_validator/custom_model/[A-Za-z0-9._-]+\.crfsuite$ ]]; then
    note "CUSTOM_MODEL_PATH in $env_file must be relative, src/address_validator/custom_model/<name>.crfsuite, so each release loads its own"
    return 1
  fi
  if [[ ! -f "$release/$value" ]]; then
    note "$build has no such model as CUSTOM_MODEL_PATH in $env_file names"
    return 1
  fi
}

# Through a unit, so the DSN stays systemd's to read. The unit skips a database
# that is current, or ahead (a rollback). Installed from the release first: the
# core installs units after this hook.
migrate() { # <target>
  local unit="$PROJECT-migrate@.service"
  if [[ ! -f "$release/$UNITS_DIR/$unit" ]]; then
    note "$build has no $unit, so nothing migrated"
    return 1
  fi
  if ! cmp -s "$release/$UNITS_DIR/$unit" "$UNIT_DIR/$unit"; then
    sudo -n install -m 644 "$release/$UNITS_DIR/$unit" "$UNIT_DIR/$unit"
    sudo -n systemctl daemon-reload
  fi
  if ! sudo -n systemctl start "$PROJECT-migrate@$build.service"; then
    note "the migration failed: journalctl -t $PROJECT-migrate -n 50"
    return 1
  fi
}

# The API alone. Every oneshot returns 2, "no check": forcing one would delete
# rows (audit-archive, cache-sweep), or fail a good deploy because the sidecar is
# down (libpostal-probe). OnFailure= and the monitors report those.
verify() { # <unit> <want>
  local id lines
  [[ "$1" == "$PROJECT.service" ]] || return 2
  # shellcheck disable=SC2016  # $want is jq's
  verify_http_health http://127.0.0.1:8000/api/v2/health "$2" \
    '.status == "ok" and .database == "ok" and .revision == $want'
  # Health can't see a model that failed to load; the new process logged it.
  id="$(systemctl show -p InvocationID --value "$1")"
  if [[ -z "$id" ]]; then
    note "systemd names no invocation of $1, so its journal can't be read"
    return 1
  fi
  sudo -n journalctl --sync 2>/dev/null || :
  lines="$(journalctl --quiet --no-pager -o cat "_SYSTEMD_INVOCATION_ID=$id")"
  # Health passed, so an unread journal is said, not failed.
  if [[ -z "$lines" ]]; then
    note "no journal lines from $1's new process, so a fall back to the bundled model would not show"
  fi
  if [[ "$lines" == *"using bundled model"* ]]; then
    note "$1 on $2 fell back to the bundled model: see CUSTOM_MODEL_PATH, and journalctl -u $1"
    return 1
  fi
}
