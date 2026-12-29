"""The build id ``/api/v2/health`` reports (#485)."""

from pathlib import Path

import pytest

from address_validator.core import revision
from address_validator.core.revision import read_revision

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_reads_the_release_file(tmp_path: Path) -> None:
    (tmp_path / "REVISION").write_text("0123456789ab\n")
    assert read_revision(tmp_path / "REVISION") == "0123456789ab"


def test_dev_without_a_file(tmp_path: Path) -> None:
    assert read_revision(tmp_path / "REVISION") == "dev"


@pytest.mark.parametrize("content", ["", " \n"])
def test_unknown_when_empty(tmp_path: Path, content: str) -> None:
    """A release whose build id was lost is not a dev checkout."""
    (tmp_path / "REVISION").write_text(content)
    assert read_revision(tmp_path / "REVISION") == "unknown"


def test_unknown_when_unreadable(tmp_path: Path) -> None:
    (tmp_path / "REVISION").mkdir()
    assert read_revision(tmp_path / "REVISION") == "unknown"


def test_the_file_is_at_the_root_of_the_running_code() -> None:
    """Beside pyproject.toml, wherever the code runs: never the working directory."""
    assert revision.REVISION_FILE == REPO_ROOT / "REVISION"
