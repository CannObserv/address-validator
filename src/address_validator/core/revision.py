"""The build this process runs, for ``GET /api/v2/health`` (#485).

A release built by ``scripts/deploy.sh`` has a ``REVISION`` file at its root,
holding the 12-character commit it was built from. A checkout has none and
reports ``dev``.

Read once, at import: the process keeps reporting the build it started from,
whatever happens to the file later. Found from this file, not the working
directory, so it always describes the code that is running.
"""

from pathlib import Path

# src/address_validator/core/revision.py → the release or checkout root.
REVISION_FILE = Path(__file__).resolve().parents[3] / "REVISION"


def read_revision(path: Path) -> str:
    """Return the build id in *path*: ``dev`` without the file, ``unknown`` if it says nothing."""
    try:
        return path.read_text(encoding="utf-8").strip() or "unknown"
    except FileNotFoundError:
        return "dev"
    except (OSError, UnicodeDecodeError):
        return "unknown"


REVISION = read_revision(REVISION_FILE)
