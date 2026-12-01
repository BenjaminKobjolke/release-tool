"""Shared fixture builders for ReleaseCreator tests."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from release_tool.create_config import BatsConfig, CreateConfig, PublishChannel
from release_tool.github_publisher import GitHubReleaseConfig


def make_config(
    *,
    publish: str | None = "tools/publish.bat",
    english_only: bool = False,
    versioning: str = "build",
    label_format: str = "{version}_{build}",
    notes_label_format: str = "{version}_{build}",
    build_self_contained: bool = False,
    semver_patch_max: int | None = None,
    publish_channels: list[PublishChannel] | None = None,
    github_release: GitHubReleaseConfig | None = None,
) -> CreateConfig:
    bats = BatsConfig(
        version_get="tools/version_get.bat",
        build_get="tools/build_get.bat",
        build_increment="tools/build_increment.bat",
        build_decrement="tools/build_decrement.bat",
        translate="tools/translate.bat",
        build="tools/build.bat",
        publish=publish,
    )
    return CreateConfig(
        scope="app",
        publish_platform="Store",
        notes_dir="release_notes",
        en_file="en.json",
        label_format=label_format,
        notes_label_format=notes_label_format,
        versioning=versioning,
        previous_version_file="tools/previous_version.txt",
        english_only=english_only,
        build_self_contained=build_self_contained,
        publish_channels=publish_channels or [],
        bats=bats,
        github_release=github_release,
        semver_patch_max=semver_patch_max,
    )


@pytest.fixture(name="mock_has_staged_changes", autouse=True)
def mock_has_staged_changes():
    with patch("release_tool.release_creator.has_staged_changes", return_value=True) as mock:
        yield mock


@pytest.fixture(name="mock_ensure_free_label", autouse=True)
def mock_ensure_free_label():
    with patch(
        "release_tool.release_creator.ensure_free_label",
        side_effect=lambda label, *_args, **_kwargs: label,
        create=True,
    ) as mock:
        yield mock


def prepare_notes(root: Path, label: str = "1.0.0_22") -> None:
    """Create release_notes/<label>/en.json so the notes step is satisfied."""
    notes = root / "release_notes" / label
    notes.mkdir(parents=True)
    (notes / "en.json").write_text("{}")


def ran(mock_run: MagicMock) -> list[list[str]]:
    """Return the command lists passed to the mocked run_command."""
    return [call.args[0] for call in mock_run.call_args_list]


def uses(cmds: list[list[str]], needle: str) -> bool:
    return any(needle in part for cmd in cmds for part in cmd)
