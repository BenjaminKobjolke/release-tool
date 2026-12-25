"""Tests for what npm and the registry must allow before a release."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from release_tool.exceptions import NpmReleaseError
from release_tool.npm_config import NpmAccess, NpmConfig, NpmMode
from release_tool.npm_package import PackageId
from release_tool.npm_preflight import NpmPreflight
from release_tool.npm_registry import NpmRegistry, Published, Uploaded


@pytest.fixture
def registry() -> MagicMock:
    """npmjs with @demo/core@1.0.0, restricted, and nothing waiting for approval."""
    registry = MagicMock(spec=NpmRegistry)
    registry.url = "https://registry.npmjs.org/"
    registry.is_local = False
    registry.npm_version.return_value = (11, 21, 2)
    registry.account.return_value = "shilo"
    registry.published.return_value = Published(frozenset({"1.0.0"}), "1.0.0")
    registry.visibility.return_value = NpmAccess.RESTRICTED
    registry.staged.return_value = None
    return registry


def _preflight(
    registry: MagicMock,
    version: str = "1.1.0",
    *,
    name: str = "@demo/core",
    mode: NpmMode = NpmMode.STAGE,
    tag: str = "latest",
    first_publish: bool = False,
    dry_run: bool = False,
) -> NpmPreflight:
    return NpmPreflight(
        registry,
        PackageId(name, version),
        NpmConfig(Path("."), NpmAccess.RESTRICTED, mode, tag),
        first_publish=first_publish,
        dry_run=dry_run,
    )


def _refused(preflight: NpmPreflight, message: str) -> None:
    with pytest.raises(NpmReleaseError, match=message):
        preflight.run()


class TestExistingPackage:
    def test_next_version_is_fine(self, registry: MagicMock) -> None:
        preflight = _preflight(registry)
        preflight.run()
        assert preflight.account == "shilo"
        assert preflight.published is not None

    def test_version_exists(self, registry: MagicMock) -> None:
        _refused(_preflight(registry, "1.0.0"), "1.0.0 is already on")

    @pytest.mark.parametrize("latest", ["2.0.0", "1.10.0", "1.1.1"])
    def test_latest_never_moves_back(self, registry: MagicMock, latest: str) -> None:
        registry.published.return_value = Published(frozenset({latest}), latest)
        _refused(_preflight(registry), f"latest.*{latest}")
        # An older line is fine under another tag.
        _preflight(registry, tag="v1-lts").run()

    def test_release_after_its_own_prerelease(self, registry: MagicMock) -> None:
        registry.published.return_value = Published(frozenset({"1.1.0-rc.1"}), "1.1.0-rc.1")
        _preflight(registry).run()

    def test_never_changes_visibility(self, registry: MagicMock) -> None:
        registry.visibility.return_value = NpmAccess.PUBLIC
        _refused(_preflight(registry), "is public on the registry")

    def test_unscoped_packages_are_always_public(self, registry: MagicMock) -> None:
        _preflight(registry, name="demo").run()
        registry.visibility.assert_not_called()

    def test_first_publish_flag_does_not_fit(self, registry: MagicMock) -> None:
        _refused(_preflight(registry, first_publish=True), "already exists")


class TestNewPackage:
    @pytest.fixture(autouse=True)
    def _unknown_name(self, registry: MagicMock) -> None:
        registry.published.return_value = None

    def test_staging_is_refused(self, registry: MagicMock) -> None:
        _refused(_preflight(registry, first_publish=True), "0.0.0-stage")

    def test_needs_the_flag(self, registry: MagicMock) -> None:
        _refused(_preflight(registry, mode=NpmMode.DIRECT), "--first-publish")
        _preflight(registry, mode=NpmMode.DIRECT, first_publish=True).run()

    def test_empty_rehearsal_registry(self, registry: MagicMock) -> None:
        registry.is_local = True
        _preflight(registry).run()
        registry.visibility.assert_not_called()


class TestStaging:
    def test_old_npm_cannot_stage(self, registry: MagicMock) -> None:
        registry.npm_version.return_value = (11, 6, 2)
        _refused(_preflight(registry), "11.15")
        _preflight(registry, mode=NpmMode.DIRECT).run()

    def test_a_version_that_already_waits(self, registry: MagicMock) -> None:
        registry.staged.return_value = Uploaded("digest", "next", "id-0")
        _refused(_preflight(registry), "already staged under tag next.*id-0")

    def test_direct_mode_does_not_need_the_stage_list(self, registry: MagicMock) -> None:
        _preflight(registry, mode=NpmMode.DIRECT).run()
        registry.staged.assert_not_called()


class TestProblems:
    def test_every_problem_is_named_at_once(self, registry: MagicMock) -> None:
        registry.account.side_effect = NpmReleaseError("not logged in")
        _refused(_preflight(registry, "1.0.0"), "(?s)not logged in.*already on")
        # It would only repeat that nobody is logged in.
        registry.staged.assert_not_called()

    def test_a_dry_run_only_warns(
        self, registry: MagicMock, caplog: pytest.LogCaptureFixture
    ) -> None:
        registry.account.side_effect = NpmReleaseError("not logged in")
        _preflight(registry, "1.0.0", dry_run=True).run()
        assert "A real run would stop: not logged in" in caplog.text
        assert "1.0.0 is already on" in caplog.text


class TestSecondRun:
    def test_sees_what_changed(self, registry: MagicMock) -> None:
        preflight = _preflight(registry)
        preflight.run()
        registry.published.return_value = Published(frozenset({"1.0.0", "1.1.0"}), "1.1.0")
        _refused(preflight, "1.1.0 is already on")

    def test_refuses_another_login(self, registry: MagicMock) -> None:
        preflight = _preflight(registry)
        preflight.run()
        registry.account.return_value = "somebody-else"
        _refused(preflight, "from shilo to somebody-else")

    def test_does_not_ask_npm_for_its_version_again(self, registry: MagicMock) -> None:
        preflight = _preflight(registry)
        preflight.run()
        preflight.run()
        registry.npm_version.assert_called_once_with()
