"""``scripts/model/deploy.py``: stage a model, then mark its batch (#485).

Staging never restarts anything, and marking refuses until the service's own
copy of the model is the one named: a restart that loaded the old model used to
mark the batch deployed all the same.
"""

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
import usaddress
from model import deploy

SLUG = "multi_unit"


@pytest.fixture
def model(tmp_path: Path) -> Path:
    path = tmp_path / "usaddr-new.crfsuite"
    shutil.copy2(usaddress.MODEL_PATH, path)
    return path


@pytest.fixture(autouse=True)
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A scratch checkout: no test may touch the committed model or a manifest."""
    root = tmp_path / "checkout"
    monkeypatch.setattr(deploy, "DEPLOY_PATH", root / deploy.MODEL_IN_TREE)
    monkeypatch.setattr(deploy, "BATCHES_DIR", root / "training" / "batches")
    return root


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The service's WorkingDirectory, holding some other model."""
    root = tmp_path / "live"
    path = root / deploy.MODEL_IN_TREE
    path.parent.mkdir(parents=True)
    path.write_bytes(b"the old model")
    monkeypatch.setattr(deploy, "_service", lambda: (root, time.time() + 60))
    return root


@pytest.fixture
def marked(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    async def fake(dsn: str, slug: str) -> bool:
        calls.append((dsn, slug))
        return True

    monkeypatch.setattr(deploy, "_transition_batch", fake)
    monkeypatch.setenv("VALIDATION_CACHE_DSN", "postgresql+asyncpg://scratch")
    return calls


class TestStage:
    def test_copies_the_model_and_marks_only_the_manifest(
        self, model: Path, checkout: Path, marked: list, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        manifest = checkout / "training" / "batches" / "b" / "manifest.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(json.dumps({"output_model": model.name, "deployed": False}))
        monkeypatch.setattr(
            subprocess, "run", lambda *a, **k: pytest.fail(f"staging ran a command: {a}")
        )

        assert deploy.main(["--model", str(model)]) == 0

        assert (checkout / deploy.MODEL_IN_TREE).read_bytes() == model.read_bytes()
        assert json.loads(manifest.read_text())["deployed"] is True
        assert marked == []

    def test_a_model_that_does_not_load_is_not_copied(self, model: Path, checkout: Path) -> None:
        model.write_bytes(b"not a model")
        assert deploy.main(["--model", str(model)]) == 1
        assert not (checkout / deploy.MODEL_IN_TREE).exists()

    @pytest.mark.parametrize("gone", ["--restart", "--smoke-test"])
    def test_the_restart_flags_are_gone(self, model: Path, gone: str) -> None:
        with pytest.raises(SystemExit) as exit_:
            deploy.main(["--model", str(model), gone])
        assert exit_.value.code == 2

    def test_batch_without_mark_is_refused(self, model: Path, checkout: Path) -> None:
        """The old spelling of "deploy and mark": say so, don't half-do it."""
        with pytest.raises(SystemExit) as exit_:
            deploy.main(["--model", str(model), "--batch", SLUG])
        assert exit_.value.code == 2
        assert not (checkout / deploy.MODEL_IN_TREE).exists()


class TestMark:
    ARGS = ("--mark-deployed", "--batch", SLUG)

    def test_marks_once_the_service_has_the_model(
        self, model: Path, service: Path, marked: list, checkout: Path
    ) -> None:
        shutil.copy2(model, service / deploy.MODEL_IN_TREE)
        assert deploy.main(["--model", str(model), *self.ARGS]) == 0
        assert marked == [("postgresql+asyncpg://scratch", SLUG)]
        assert not (checkout / deploy.MODEL_IN_TREE).exists()  # marking copies nothing

    def test_refuses_while_the_service_has_another_model(
        self, model: Path, service: Path, marked: list, capsys: pytest.CaptureFixture
    ) -> None:
        assert deploy.main(["--model", str(model), *self.ARGS]) == 1
        assert marked == []
        assert str(service) in capsys.readouterr().err

    def test_refuses_when_the_service_has_no_model(
        self, model: Path, service: Path, marked: list
    ) -> None:
        (service / deploy.MODEL_IN_TREE).unlink()
        assert deploy.main(["--model", str(model), *self.ARGS]) == 1
        assert marked == []

    def test_refuses_until_the_service_restarts_on_it(
        self, model: Path, service: Path, marked: list, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A pull puts the model in the checkout; the process still has the old one."""
        shutil.copy2(model, service / deploy.MODEL_IN_TREE)
        monkeypatch.setattr(deploy, "_service", lambda: (service, time.time() - 3600))
        os.utime(service / deploy.MODEL_IN_TREE)
        assert deploy.main(["--model", str(model), *self.ARGS]) == 1
        assert marked == []

    def test_refuses_when_the_service_is_down(
        self, model: Path, marked: list, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(deploy, "_service", lambda: None)
        assert deploy.main(["--model", str(model), *self.ARGS]) == 1
        assert marked == []

    def test_refuses_without_a_dsn(
        self, model: Path, service: Path, marked: list, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shutil.copy2(model, service / deploy.MODEL_IN_TREE)
        monkeypatch.delenv("VALIDATION_CACHE_DSN")
        assert deploy.main(["--model", str(model), *self.ARGS]) == 1
        assert marked == []

    def test_a_failed_update_fails_the_command(
        self, model: Path, service: Path, marked: list, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shutil.copy2(model, service / deploy.MODEL_IN_TREE)

        async def fail(_dsn: str, _slug: str) -> bool:
            return False

        monkeypatch.setattr(deploy, "_transition_batch", fail)
        assert deploy.main(["--model", str(model), *self.ARGS]) == 1

    def test_needs_a_batch(self, model: Path) -> None:
        with pytest.raises(SystemExit) as exit_:
            deploy.main(["--model", str(model), "--mark-deployed"])
        assert exit_.value.code == 2


class TestService:
    def _systemctl(self, monkeypatch: pytest.MonkeyPatch, stdout: str) -> None:
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda *a, **_k: subprocess.CompletedProcess(a[0], 0, stdout=stdout, stderr=""),
        )

    def test_follows_the_link_to_the_release(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        release = tmp_path / "releases" / "0123456789ab"
        release.mkdir(parents=True)
        (tmp_path / "live").symlink_to(release)
        self._systemctl(
            monkeypatch,
            f"WorkingDirectory={tmp_path / 'live'}\nActiveState=active\n"
            "ActiveEnterTimestamp=@1798567059\n",
        )
        assert deploy._service() == (release, 1798567059.0)

    @pytest.mark.parametrize("state", ["inactive", "failed", "activating"])
    def test_none_when_it_is_not_running(self, state: str, monkeypatch: pytest.MonkeyPatch) -> None:
        self._systemctl(
            monkeypatch, f"WorkingDirectory=\nActiveState={state}\nActiveEnterTimestamp=\n"
        )
        assert deploy._service() is None


class TestTransition:
    async def test_marks_the_row_and_says_when_there_is_none(self, db) -> None:
        from sqlalchemy import text  # noqa: PLC0415

        from address_validator.services.training_batches import (  # noqa: PLC0415
            create_batch,
            transition_status,
        )
        from tests.conftest import TEST_CACHE_DSN  # noqa: PLC0415

        batch_id = await create_batch(db, slug="b485", description="d")
        await transition_status(db, batch_id=batch_id, target="active")

        assert await deploy._transition_batch(TEST_CACHE_DSN, "b485") is True
        async with db.connect() as conn:
            row = (
                await conn.execute(text("SELECT status, current_step FROM training_batches"))
            ).one()
        assert tuple(row) == ("deployed", "deployed")
        assert await deploy._transition_batch(TEST_CACHE_DSN, "b485") is True  # again: no change
        assert await deploy._transition_batch(TEST_CACHE_DSN, "no-such-batch") is False

    @pytest.mark.parametrize(
        ("path", "step"), [((), None), (("active", "deployed", "observing"), "observing")]
    )
    async def test_a_batch_that_cannot_move_is_an_error_and_left_alone(
        self, db, path: tuple[str, ...], step: str | None
    ) -> None:
        from sqlalchemy import text  # noqa: PLC0415

        from address_validator.services.training_batches import (  # noqa: PLC0415
            advance_step,
            create_batch,
            transition_status,
        )
        from tests.conftest import TEST_CACHE_DSN  # noqa: PLC0415

        batch_id = await create_batch(db, slug="b485", description="d")
        for target in path:
            await transition_status(db, batch_id=batch_id, target=target)
        if step:
            await advance_step(db, batch_id=batch_id, step=step)

        assert await deploy._transition_batch(TEST_CACHE_DSN, "b485") is False
        async with db.connect() as conn:
            row = (
                await conn.execute(text("SELECT status, current_step FROM training_batches"))
            ).one()
        assert tuple(row) == ((path or ("planned",))[-1], step)
