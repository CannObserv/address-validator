"""``.skills/pr_merge`` reads ``on-green`` and stays committed (#470).

shipping-work's ``pr-merge.sh mode`` reads it from the primary checkout: one
word, ``review`` or ``on-green``; absent is ``review``, anything else exit 2.
Losing it silently returns every ship to stopping at an open PR. Pure parse,
by the vendored reader's grammar (whole-line ``#`` comments and blank lines
ignored), so it runs on every host.
"""

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
KNOB_REL = ".skills/pr_merge"


def _words(text: str) -> list[str]:
    return [
        word
        for line in text.splitlines()
        if line.split() and not line.split()[0].startswith("#")
        for word in line.split()
    ]


def test_the_knob_says_on_green() -> None:
    assert _words((REPO_ROOT / KNOB_REL).read_text(encoding="utf-8")) == ["on-green"]


def test_the_knob_is_a_regular_tracked_file() -> None:
    path = REPO_ROOT / KNOB_REL
    assert path.is_file() and not path.is_symlink()
    tracked = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "--error-unmatch", KNOB_REL],
        capture_output=True,
        text=True,
        check=False,
    )
    assert tracked.returncode == 0, f"{KNOB_REL} is not tracked: only a committed knob ships"


def test_the_grammar_reads_comments_and_blanks_as_nothing() -> None:
    assert _words("# on-green\n\n  review  \n") == ["review"]
