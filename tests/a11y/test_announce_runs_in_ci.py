"""CI really runs the announcement guard (#521).

Without ``A11Y_TIERS=announce`` it skips, and pytest exits 0, so the step would be green
having checked nothing. ``tests/ci/test_gate_workflow.py`` reads a step's command only.
"""

import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]


def test_the_ci_step_is_the_contract_row() -> None:
    doc = (REPO / "docs" / "ACCESSIBILITY.md").read_text(encoding="utf-8")
    rows = re.findall(r"^- guard: announce \| ci \| A11Y_TIERS=announce (.+)$", doc, re.M)
    assert len(rows) == 1
    workflow = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    steps = yaml.safe_load(workflow)["jobs"]["gate"]["steps"]
    ran = [step for step in steps if "test_a11y_announce.py" in str(step.get("run", ""))]
    assert [step["run"] for step in ran] == rows
    assert ran[0].get("env") == {"A11Y_TIERS": "announce"}
    assert not {"if", "continue-on-error"} & set(ran[0])
