"""Every swap a person can start is one the announcement guard tries (#521)."""

import re
from pathlib import Path

import address_validator

TEMPLATES = Path(address_validator.__file__).parent / "templates"
REQUEST = re.compile(r"""\bhx-(?:get|post|put|patch|delete)=["']([^"']+)""")


def test_every_swap_has_an_entry(a11y_interactions: dict[str, list[dict]]) -> None:
    """Counted in the templates, where each control is written once. Paths under
    ``_partials`` load by themselves, and say nothing."""
    found = [
        f"{path.relative_to(TEMPLATES)}: {url}"
        for path in sorted(TEMPLATES.rglob("*.html"))
        for url in REQUEST.findall(path.read_text(encoding="utf-8"))
        if "/_partials/" not in url
    ]
    listed = [swap["name"] for swap in a11y_interactions["swaps"]]
    assert len(found) == len(listed), f"in the templates: {found}; in a11y_interactions: {listed}"
