#!/usr/bin/env bash
# Ship-gate wrapper (#394): wraps the vendored shipping-work gate, never forks
# it. SKILL.md Step 1 resolves this file ahead of the vendored one (#301).
#
# address_validator is not installed into the venv (no [build-system]); the
# unit runs it with PYTHONPATH=src, and pytest gets it from pyproject's
# `pythonpath`. The gate's import check runs a bare `python -c "import
# address_validator"`, so it needs the same path. PYTHONPATH is in the gate's
# stamp key, so a pass recorded here is not reused by an unwrapped run.
#
# No env file is loaded: tests/conftest.py sets everything the suite needs,
# and /etc/address-validator/.env points at the production database.
#
# Integration tier (#470): the stock gate deselects `integration`-marked
# tests, and CI's `test` job skips entirely on a commit carrying gate/local.
# So the attestation covers the whole suite, this wrapper runs the integration
# tier first and records its own pass with gate-stamp.sh, keyed apart from the
# stock gate's (shipping-work references/attestation.md, "What to skip").
set -euo pipefail
PROJECT_ROOT=$(git rev-parse --show-toplevel)
cd "$PROJECT_ROOT"
DELEGATE="skills/shipping-work/scripts/pre-ship.sh"
STAMP="skills/shipping-work/scripts/gate-stamp.sh"
for f in "$DELEGATE" "$STAMP"; do
  [[ -f "$f" ]] || {
    echo "ERROR: vendored gate missing at $f" >&2
    echo "       fix: bash .skills/doctor.sh" >&2
    exit 2
  }
done
export PYTHONPATH=src

INTEGRATION=(uv run pytest -m integration --no-cov)

# The key: the tree (the index under a commit hook), PYTHONPATH, the command
# and the tool versions it ran under. Exit 3 = not stampable (dirty tree):
# run, record nothing.
integration_key() {
  local uv_v py_v args=()
  uv_v=$(uv --version 2>&1 | sed -n 1p) || return 2
  py_v=$(uv run python --version 2>/dev/null) || return 2
  if [[ "${PRE_COMMIT:-}" == "1" ]]; then args+=(--index); fi
  bash "$STAMP" key ${args[@]+"${args[@]}"} --env PYTHONPATH --env PYTEST_ADDOPTS \
    --extra "address-validator pre-ship integration: ${INTEGRATION[*]}" \
    --extra "uv=[$uv_v] python=[$py_v]"
}

KEY=""
RC=0
KEY=$(integration_key) || RC=$?
[[ $RC -eq 0 ]] || KEY=""
if [[ -n "$KEY" ]] && RECORD=$(bash "$STAMP" check "$KEY"); then
  echo "Pre-ship (integration tier): this exact tree already passed — not re-running."
  echo "  recorded: $RECORD"
else
  echo "=== Integration tests (pytest -m integration) ==="
  START=$SECONDS
  "${INTEGRATION[@]}" || {
    echo "" >&2
    echo "Pre-ship checks FAILED:" >&2
    echo "  - Integration tests (pytest -m integration)" >&2
    exit 1
  }
  if [[ -n "$KEY" ]]; then
    AFTER=$(integration_key) || AFTER=""
    if [[ "$AFTER" == "$KEY" ]]; then
      bash "$STAMP" write "$KEY" --label "pre-ship integration tier" \
        --seconds "$((SECONDS - START))" \
        || echo "NOTE: the integration pass was not recorded" >&2
    else
      echo "NOTE: files changed during the integration run — pass not recorded" >&2
    fi
  fi
fi

exec bash "$DELEGATE" "$@"
