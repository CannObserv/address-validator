"""Drift guard for the USPS canary's spec list (GH #516).

``scripts/usps_canary.sh`` compares each published USPS spec with the vendored
copy and reports any other spec the portal links. A re-vendored spec missing
from its list makes every run report an anomaly, so the list is held to the
files in ``docs/``. Reads the script; never runs it (each run is billable).
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
CANARY = REPO_ROOT / "scripts" / "usps_canary.sh"


def test_canary_checks_every_vendored_spec() -> None:
    match = re.search(r"^VENDORED_SPECS=\(([^)]*)\)$", CANARY.read_text(encoding="utf-8"), re.M)
    assert match, "scripts/usps_canary.sh no longer declares VENDORED_SPECS=(...) on one line"
    listed = match.group(1).split()

    vendored = [p.stem.removeprefix("usps-") for p in (REPO_ROOT / "docs").glob("usps-*.yaml")]
    assert sorted(listed) == sorted(vendored), (
        "VENDORED_SPECS in scripts/usps_canary.sh differs from docs/usps-*.yaml"
    )
