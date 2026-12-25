"""Tests for the npm publish order, refusals, approval and outcome."""

import base64
import hashlib
import io
import json
import tarfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from release_tool.exceptions import NpmReleaseError
from release_tool.npm_config import NpmAccess, NpmConfig, NpmMode
from release_tool.npm_registry import NpmCli, NpmRegistry, Published, Uploaded
from release_tool.npm_release import NpmRelease, NpmRunOptions

EXISTING = Published(frozenset({"1.0.0"}), "1.0.0")


class World:
    """A package folder plus fakes for the npm process and the registry."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.manifest: dict[str, Any] = {
            "name": "@demo/core",
            "version": "1.1.0",
            "scripts": {"prepublishOnly": "node check.js", "prepack": "node build.js"},
        }
        self.config = NpmConfig(root, NpmAccess.RESTRICTED, NpmMode.STAGE, "latest")
        self.options = NpmRunOptions()
        self.environ: dict[str, str] = {}
        self.interactive = True
        self.answers = ["y"]
        self.prompts: list[str] = []
        self.sleeps: list[float] = []
        self.steps: list[str] = []
        self.tampered = False

        self.cli = MagicMock(spec=NpmCli)
        self.cli.stream.side_effect = self._stream
        self.registry = MagicMock(spec=NpmRegistry)
        self.registry.url = "https://registry.npmjs.org/"
        self.registry.is_local = False
        self.registry.npm_version.return_value = (11, 21, 2)
        self.registry.account.return_value = "shilo"
        self.registry.staged.return_value = None
        self.registry.operator_command.side_effect = lambda command: f"npm {command} --pinned"
        self.registry.published.side_effect = lambda: self._step("check", EXISTING)
        self.registry.visibility.return_value = NpmAccess.RESTRICTED
        self.registry.upload.side_effect = lambda config, dry_run: self._step(
            "dry upload" if dry_run else "upload", 0
        )
        self.registry.uploaded.side_effect = lambda config: Uploaded(self.sha1, "latest", "id-1")
        # Digests of the packed file, calculated here and not by the code under test.
        self.sha1 = self.sha512 = ""

    def _step(self, name: str, result: Any) -> Any:
        self.steps.append(name)
        return result

    def _stream(self, args: list[str], cwd: Path, extra_env: dict[str, str] | None = None) -> int:
        self.steps.append(" ".join(args))
        if args[0] == "pack":
            assert extra_env is not None
            target = Path(extra_env["npm_config_pack_destination"]) / "demo-core-1.1.0.tgz"
            with tarfile.open(target, "w:gz") as tar:
                raw = json.dumps(self.manifest).encode()
                info = tarfile.TarInfo("package/package.json")
                info.size = len(raw)
                tar.addfile(info, io.BytesIO(raw))
            packed = target.read_bytes()
            self.sha1 = hashlib.sha1(packed).hexdigest()
            self.sha512 = f"sha512-{base64.b64encode(hashlib.sha512(packed).digest()).decode()}"
            self.packed_to = target.parent
        return 0

    def _confirm(self, prompt: str) -> bool:
        self.prompts.append(prompt)
        self.steps.append("ask")
        if self.tampered:
            (self.packed_to / "package.tgz").write_bytes(b"swapped")
        if not self.answers:
            raise EOFError
        return self.answers.pop(0) == "y"

    def run(self) -> bool:
        (self.root / "package.json").write_text(json.dumps(self.manifest), encoding="utf-8")
        return NpmRelease(
            self.config,
            self.options,
            cli=self.cli,
            registry_factory=lambda url, package, cwd: self.registry,
            environ=self.environ,
            interactive=lambda: self.interactive,
            confirm_fn=self._confirm,
            sleep=self.sleeps.append,
        ).run()


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def _refused(world: World, message: str) -> None:
    with pytest.raises(NpmReleaseError, match=message):
        world.run()
    assert "upload" not in world.steps


class TestOrder:
    def test_real_run(self, world: World, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level("INFO"):
            assert world.run() is True

        assert world.steps == [
            "check",
            "run prepublishOnly",
            "pack --no-dry-run --no-ignore-scripts",
            "ask",
            "check",
            "upload",
        ]
        assert world.prompts == [
            "Stage @demo/core@1.1.0 on https://registry.npmjs.org/ "
            "as restricted with tag latest? [y/N]"
        ]
        assert "npm stage approve id-1 --pinned" in caplog.text
        assert "waits for" in caplog.text
        assert "Published" not in caplog.text
        for shown in (world.sha512, "shilo", "package.json"):
            assert shown in caplog.text

    def test_no_prepublish_script_means_no_script_run(self, world: World) -> None:
        world.manifest["scripts"] = {}
        world.run()
        assert not any(step.startswith("run ") for step in world.steps)

    def test_failed_script_stops(self, world: World) -> None:
        world.cli.stream.side_effect = None
        world.cli.stream.return_value = 1
        _refused(world, "prepublishOnly")

    def test_dry_run_runs_no_script_and_asks_nothing(self, world: World) -> None:
        world.options = NpmRunOptions(dry_run=True)
        world.interactive = False
        world.environ = {"CI": "true"}

        assert world.run() is True
        assert world.steps == ["check", "pack --no-dry-run --ignore-scripts", "dry upload"]

    def test_dry_run_reports_registry_problems_and_goes_on(
        self, world: World, caplog: pytest.LogCaptureFixture
    ) -> None:
        world.options = NpmRunOptions(dry_run=True)
        world.registry.account.side_effect = NpmReleaseError("not logged in")
        world.manifest["version"] = "1.0.0"

        assert world.run() is True
        assert "not logged in" in caplog.text
        assert "1.0.0 is already" in caplog.text
        assert world.steps[-1] == "dry upload"


class TestApproval:
    def test_declining_uploads_nothing(self, world: World) -> None:
        world.answers = ["n"]
        assert world.run() is False
        assert "upload" not in world.steps

    def test_end_of_input_is_a_no(self, world: World) -> None:
        world.answers = []
        assert world.run() is False
        assert "upload" not in world.steps

    def test_needs_a_terminal(self, world: World) -> None:
        world.interactive = False
        _refused(world, "terminal")
        assert world.steps == []

    @pytest.mark.parametrize("name", ["CI", "TICKETS_WATCHER_COMMAND_RUN"])
    def test_refuses_unattended_runs(self, world: World, name: str) -> None:
        world.environ = {name: "1"}
        _refused(world, name)
        assert world.steps == []

    def test_rehearsal_needs_no_person(self, world: World) -> None:
        world.options = NpmRunOptions(rehearse="http://127.0.0.1:4873/")
        world.registry.is_local = True
        world.registry.published.side_effect = lambda: None
        world.interactive = False
        world.answers = []

        assert world.run() is True
        assert world.prompts == []
        assert world.steps[-1] == "upload"
        world.registry.visibility.assert_not_called()

    def test_another_login_while_asking(self, world: World) -> None:
        world.registry.account.side_effect = ["shilo", "somebody-else"]
        _refused(world, "somebody-else")
        assert "ask" in world.steps

    def test_tarball_changed_while_asking(self, world: World) -> None:
        world.tampered = True
        _refused(world, "changed")


class TestSecondCheck:
    def test_state_is_checked_again_after_approval(self, world: World) -> None:
        answers = iter([EXISTING, Published(frozenset({"1.0.0", "1.1.0"}), "1.1.0")])
        world.registry.published.side_effect = lambda: next(answers)
        _refused(world, "1.1.0 is already")
        assert "ask" in world.steps


def test_first_version_of_a_new_package(world: World) -> None:
    world.registry.published.side_effect = lambda: None
    world.config = NpmConfig(world.root, NpmAccess.RESTRICTED, NpmMode.DIRECT, "latest")
    world.options = NpmRunOptions(first_publish=True)
    world.registry.uploaded.side_effect = lambda config: Uploaded(world.sha512)
    assert world.run() is True
    assert world.prompts[0].startswith("Publish @demo/core@1.1.0 (NEW package)")


class TestOutcome:
    @pytest.fixture(autouse=True)
    def _direct(self, world: World) -> None:
        world.config = NpmConfig(world.root, NpmAccess.RESTRICTED, NpmMode.DIRECT, "latest")

    def _uploads(self, world: World, exit_code: int, *found: str | None) -> None:
        answers = iter(found)
        world.registry.upload.side_effect = lambda config, dry_run: world._step(
            "upload", exit_code
        )

        def uploaded(config: NpmConfig) -> Uploaded | None:
            digest = next(answers, None)
            if digest == "same":
                return Uploaded(world.sha512)
            return Uploaded(digest) if digest else None

        world.registry.uploaded.side_effect = uploaded

    def test_waits_until_the_registry_shows_it(self, world: World) -> None:
        self._uploads(world, 0, None, None, "same")
        assert world.run() is True
        assert len(world.sleeps) == 2

    def test_lost_answer_is_settled_by_the_digest(
        self, world: World, caplog: pytest.LogCaptureFixture
    ) -> None:
        self._uploads(world, 1, "same")
        assert world.run() is True
        assert "reported an error" in caplog.text
        assert world.steps.count("upload") == 1

    def test_different_content_under_our_version(self, world: World) -> None:
        self._uploads(world, 1, "sha512-other")
        with pytest.raises(NpmReleaseError, match="different content"):
            world.run()

    def test_staged_under_another_tag_is_not_success(self, world: World) -> None:
        world.config = NpmConfig(world.root, NpmAccess.RESTRICTED, NpmMode.STAGE, "latest")
        self._uploads(world, 1)
        world.registry.uploaded.side_effect = lambda config: Uploaded(world.sha1, "next", "id-0")
        with pytest.raises(NpmReleaseError, match="tag next"):
            world.run()

    def test_accepted_but_never_visible_is_not_success(self, world: World) -> None:
        self._uploads(world, 0)
        with pytest.raises(NpmReleaseError, match="Do not publish again"):
            world.run()
        assert world.steps.count("upload") == 1

    def test_failed_upload_is_an_error_without_a_retry(self, world: World) -> None:
        self._uploads(world, 1)
        with pytest.raises(NpmReleaseError, match="npm view @demo/core@1.1.0 --pinned"):
            world.run()
        assert world.steps.count("upload") == 1

    def test_failed_lookup_while_verifying_is_not_success(self, world: World) -> None:
        self._uploads(world, 0)
        world.registry.uploaded.side_effect = NpmReleaseError("offline")
        with pytest.raises(NpmReleaseError, match="offline"):
            world.run()
