"""Put a trained usaddress model into the app, in two steps.

1. Stage: validate the model, copy it to the committed path and set the batch
   manifest's ``deployed`` flag. Commit both, merge, and deploy the merge
   (docs/DEPLOYMENT.md). Nothing is restarted here: the service loads the model
   its own build carries, not this checkout's.

       python scripts/model/deploy.py --model training/models/usaddr-multi-unit.crfsuite

2. Mark: after that deploy, move the batch to ``deployed`` in the database.
   Refuses unless the model where the service runs is the one named. Needs
   ``VALIDATION_CACHE_DSN``.

       python scripts/model/deploy.py --model training/models/usaddr-multi-unit.crfsuite \\
           --mark-deployed --batch multi_unit
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pycrfsuite
import usaddress

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
MODEL_IN_TREE = Path("src/address_validator/custom_model/usaddr-custom.crfsuite")
DEPLOY_PATH = PROJECT_ROOT / MODEL_IN_TREE
BATCHES_DIR = PROJECT_ROOT / "training" / "batches"
SERVICE = "address-validator.service"
SHOW = [
    f"--property={name}" for name in ("WorkingDirectory", "ActiveState", "ActiveEnterTimestamp")
]

# Ensure the src/ layout is importable when run directly
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from address_validator.core.pipeline_version import fingerprint_model_file  # noqa: E402


def _validate_model(model_path: Path) -> bool:
    """Verify the model file loads and can parse a simple address."""
    original_tagger = usaddress.TAGGER
    try:
        tagger = pycrfsuite.Tagger()
        tagger.open(str(model_path))

        usaddress.TAGGER = tagger
        result = usaddress.parse("123 Main St, Springfield, IL 62701")
        if not result:
            print("Error: model produced no output for smoke test address", file=sys.stderr)
            return False

        print(f"Model validation passed ({len(tagger.labels())} labels)")
        return True
    except Exception as exc:
        print(f"Error: model validation failed: {exc}", file=sys.stderr)
        return False
    finally:
        usaddress.TAGGER = original_tagger


def _update_manifest_deployed(model_name: str) -> None:
    """Mark the corresponding manifest as deployed: true once its commit is."""
    for manifest_file in sorted(BATCHES_DIR.rglob("manifest.json")):
        with manifest_file.open() as f:
            manifest = json.load(f)
        if manifest.get("output_model") == model_name:
            manifest["deployed"] = True
            with manifest_file.open("w") as f:
                json.dump(manifest, f, indent=2)
            print(f"Updated manifest {manifest_file}: deployed=true")
            return
    print(f"Warning: no manifest found for model '{model_name}'")


def _service() -> tuple[Path, float] | None:
    """Where the service runs, its link followed, and when it started; None if it isn't running."""
    result = subprocess.run(  # noqa: S603
        ["systemctl", "show", SERVICE, "--timestamp=unix", *SHOW],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    shown = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    directory = shown.get("WorkingDirectory")
    if shown.get("ActiveState") != "active" or not directory:
        return None
    return Path(directory).resolve(), float(shown["ActiveEnterTimestamp"].removeprefix("@"))


def _service_has(model_path: Path) -> bool:
    """Whether the service runs *model_path*, from its own tree. Says why not."""
    service = _service()
    if service is None:
        print(f"Error: {SERVICE} isn't running", file=sys.stderr)
        return False
    directory, started = service
    served = directory / MODEL_IN_TREE
    if not served.is_file():
        print(f"Error: {SERVICE} runs {directory}, which has no custom model", file=sys.stderr)
        return False
    want, have = fingerprint_model_file(model_path), fingerprint_model_file(served)
    if want != have:
        print(
            f"Error: {SERVICE} runs {directory}, whose model is {have}, not {want}. "
            "Merge and deploy the staged model first.",
            file=sys.stderr,
        )
        return False
    # A checkout's files can change under the process; a release's date from its commit.
    if served.stat().st_mtime > started:
        print(f"Error: {SERVICE} started before {served} was written", file=sys.stderr)
        return False
    print(f"{SERVICE} runs {directory}, with model {have}")
    return True


async def _transition_batch(dsn: str, batch_slug: str) -> bool:
    """Move the batch to deployed, status and step. False, with the row untouched, if it can't."""
    import sqlalchemy as sa  # noqa: PLC0415
    from sqlalchemy.ext.asyncio import create_async_engine  # noqa: PLC0415

    from address_validator.db.tables import training_batches  # noqa: PLC0415
    from address_validator.services.training_batches import (  # noqa: PLC0415
        InvalidTransitionError,
        advance_step,
        get_batch_id_by_slug,
        transition_status,
    )

    engine = create_async_engine(dsn)
    try:
        batch_id = await get_batch_id_by_slug(engine, slug=batch_slug)
        if batch_id is None:
            print(f"Error: batch slug '{batch_slug}' not found in DB", file=sys.stderr)
            return False
        current = sa.select(training_batches.c.status).where(training_batches.c.id == batch_id)
        async with engine.connect() as conn:
            status = (await conn.execute(current)).scalar_one()
        if status == "deployed":
            print(f"Batch '{batch_slug}' is already deployed")
            return True
        try:
            await transition_status(engine, batch_id=batch_id, target="deployed")
        except InvalidTransitionError as exc:
            print(f"Error: batch '{batch_slug}' not marked: {exc}", file=sys.stderr)
            return False
        print(f"Batch '{batch_slug}': status → deployed")
        await advance_step(engine, batch_id=batch_id, step="deployed")
        print(f"Batch '{batch_slug}': step → deployed")
        return True
    except Exception as exc:
        print(f"Error: DB lifecycle update failed: {exc}", file=sys.stderr)
        return False
    finally:
        await engine.dispose()


def _stage(model_path: Path) -> int:
    if not _validate_model(model_path):
        return 1
    DEPLOY_PATH.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(model_path, DEPLOY_PATH)
    print(f"Copied model to {DEPLOY_PATH}")
    _update_manifest_deployed(model_path.name)

    print("\n--- Next steps ---")
    print("1. Commit the model and its batch directory, and merge")
    print("2. Deploy the merge (docs/DEPLOYMENT.md)")
    print("3. Mark the batch: this command again, with --mark-deployed --batch <slug>")
    return 0


def _mark(model_path: Path, batch_slug: str) -> int:
    if not _service_has(model_path):
        return 1
    dsn = os.environ.get("VALIDATION_CACHE_DSN", "").strip()
    if not dsn:
        print("Error: VALIDATION_CACHE_DSN not set, so no batch to mark", file=sys.stderr)
        return 1
    return 0 if asyncio.run(_transition_batch(dsn, batch_slug)) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Stage a trained usaddress model, or mark its batch deployed"
    )
    parser.add_argument("--model", required=True, help="Path to the trained .crfsuite model")
    parser.add_argument(
        "--mark-deployed",
        action="store_true",
        help="After the staged model is merged and deployed: mark --batch deployed",
    )
    parser.add_argument("--batch", help="Slug of the training batch to mark, with --mark-deployed")
    args = parser.parse_args(argv)
    if bool(args.batch) != args.mark_deployed:
        parser.error("--mark-deployed and --batch go together, after the model is deployed")

    model_path = Path(args.model)
    if not model_path.exists():
        print(f"Error: model file not found: {model_path}", file=sys.stderr)
        return 1
    return _mark(model_path, args.batch) if args.mark_deployed else _stage(model_path)


if __name__ == "__main__":
    sys.exit(main())
