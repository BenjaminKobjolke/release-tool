"""Tests for the full-release orchestration (ReleaseCreator)."""

import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from release_creator_test_helpers import (
    make_config,
    prepare_notes,
    ran,
    uses,
)
from release_creator_test_helpers import (
    mock_ensure_free_label as _mock_ensure_free_label,
)
from release_creator_test_helpers import (
    mock_has_staged_changes as _mock_has_staged_changes,
)

from release_tool.cli_support import guarded
from release_tool.create_config import PublishChannel
from release_tool.exceptions import ReleaseCreateError
from release_tool.github_publisher import GitHubReleaseConfig
from release_tool.release_creator import ReleaseCreator

pytestmark = pytest.mark.usefixtures(
    _mock_ensure_free_label.name,
    _mock_has_staged_changes.name,
)


def fail_on_build(cmd: list[str], cwd: Path, dry_run: bool = False) -> None:
    """run_command side_effect: raise once the build bat itself is invoked."""
    if any(part.endswith("build.bat") for part in cmd):
        raise ReleaseCreateError("build blew up")


def two_publish_channels() -> list[PublishChannel]:
    """A Website + Google Play channel pair, shared by the multi-channel tests."""
    return [
        PublishChannel(name="Website", bat="tools/publish_website.bat"),
        PublishChannel(name="Google Play", bat="tools/publish_play.bat"),
    ]


def label_capture(mock_capture: MagicMock, version: str = "1.0.0", build: str = "21") -> None:
    """Stub version_get/build_get so the computed label is <version>_<build+1>."""
    mock_capture.side_effect = [version, build]


class TestCommitStep:
    """A clean index skips only the commit; tag and pushes still run."""

    @pytest.mark.parametrize("missing_answer", [EOFError, TimeoutError])
    @patch("release_tool.release_creator.run_command")
    @patch("release_tool.release_creator.capture_command", side_effect=["1.0.0", "21"])
    @patch("builtins.input", side_effect=["y", "y"])
    def test_missing_commit_confirmation_defaults_to_no_successfully(
        self,
        mock_input: MagicMock,
        mock_capture: MagicMock,
        mock_run: MagicMock,
        missing_answer: type[Exception],
        tmp_path: Path,
        caplog,
    ) -> None:
        mock_input.side_effect = ["y", "y", missing_answer()]
        prepare_notes(tmp_path)
        config = make_config(publish=None, publish_channels=two_publish_channels())

        with caplog.at_level(logging.INFO):
            exit_code = guarded(
                logging.getLogger("test"), ReleaseCreator(config, tmp_path).create
            )

        assert exit_code == 0
        commands = ran(mock_run)
        assert uses(commands, "publish_website.bat")
        assert uses(commands, "publish_play.bat")
        assert not any(command[0] == "git" for command in commands)
        assert (
            "Release was built and uploaded but was not committed, tagged, or pushed"
            in caplog.text
        )

    @patch("release_tool.release_creator.GitHubPublisher")
    @patch("release_tool.release_creator.run_command")
    @patch("release_tool.release_creator.capture_command", side_effect=["1.0.0", "21"])
    @patch("builtins.input", side_effect=["y", "y"])
    def test_clean_tree_skips_commit_but_tags_and_pushes(
        self,
        mock_input: MagicMock,
        mock_capture: MagicMock,
        mock_run: MagicMock,
        mock_publisher_class: MagicMock,
        mock_has_staged_changes: MagicMock,
        tmp_path: Path,
        caplog,
    ) -> None:
        mock_has_staged_changes.return_value = False
        prepare_notes(tmp_path)
        (tmp_path / "release_notes" / "1.0.0_22" / "en.json").write_text(
            '{"title": "1.0.0_22", "notes": ["First"]}'
        )
        github_config = GitHubReleaseConfig(enabled=True, assets=["app.exe"])
        creator = ReleaseCreator(
            make_config(publish=None, github_release=github_config), tmp_path
        )

        with caplog.at_level(logging.INFO):
            assert creator.create() is True

        commands = ran(mock_run)
        assert ["git", "commit", "-m", "RELEASE (app): 1.0.0_22"] not in commands
        git_commands = [command for command in commands if command[0] == "git"]
        assert git_commands == [
            ["git", "add", "-A"],
            ["git", "tag", "1.0.0_22"],
            ["git", "push"],
            ["git", "push", "origin", "1.0.0_22"],
        ]
        mock_publisher_class.return_value.publish.assert_called_once()
        assert "Nothing to commit for 1.0.0_22; skipping git commit." in caplog.text

    @patch("release_tool.release_creator.run_command")
    @patch("release_tool.release_creator.capture_command", side_effect=["1.0.0", "21"])
    @patch("builtins.input", return_value="y")
    def test_commit_failure_still_raises(
        self,
        mock_input: MagicMock,
        mock_capture: MagicMock,
        mock_run: MagicMock,
        mock_has_staged_changes: MagicMock,
        tmp_path: Path,
    ) -> None:
        def fail_commit(cmd: list[str], cwd: Path, dry_run: bool = False) -> None:
            if cmd[:2] == ["git", "commit"]:
                raise ReleaseCreateError("commit failed")

        mock_run.side_effect = fail_commit
        prepare_notes(tmp_path)

        with pytest.raises(ReleaseCreateError, match="commit failed"):
            ReleaseCreator(make_config(publish=None), tmp_path).create()

        assert mock_has_staged_changes.return_value is True
        assert not any(command[:2] == ["git", "tag"] for command in ran(mock_run))

    @patch("release_tool.release_creator.run_command")
    @patch("release_tool.release_creator.capture_command", side_effect=["1.0.0", "21"])
    def test_dry_run_does_not_check_staged(
        self,
        mock_capture: MagicMock,
        mock_run: MagicMock,
        mock_has_staged_changes: MagicMock,
        tmp_path: Path,
    ) -> None:
        prepare_notes(tmp_path)

        ReleaseCreator(make_config(publish=None), tmp_path, dry_run=True).create()

        mock_has_staged_changes.assert_not_called()
        assert ["git", "commit", "-m", "RELEASE (app): 1.0.0_22"] in ran(mock_run)


class TestComputeLabel:
    @patch("release_tool.release_creator.capture_command")
    def test_bare_version(self, mock_capture: MagicMock, tmp_path: Path) -> None:
        label_capture(mock_capture)
        creator = ReleaseCreator(make_config(), tmp_path, dry_run=True)
        labels = creator._compute_labels()
        assert labels.shipping == "1.0.0_22"
        assert labels.previous == "1.0.0_21"

    @patch("release_tool.release_creator.capture_command")
    def test_full_label_version(self, mock_capture: MagicMock, tmp_path: Path) -> None:
        """version_get printing a full label is trimmed to the bare version."""
        mock_capture.side_effect = ["1.0.0_21", "21"]
        creator = ReleaseCreator(make_config(), tmp_path, dry_run=True)
        assert creator._compute_labels().shipping == "1.0.0_22"

    @patch("release_tool.release_creator.capture_command")
    def test_non_integer_build_raises(self, mock_capture: MagicMock, tmp_path: Path) -> None:
        mock_capture.side_effect = ["1.0.0", "not-a-number"]
        creator = ReleaseCreator(make_config(), tmp_path, dry_run=True)
        with pytest.raises(ReleaseCreateError, match="non-integer build"):
            creator._compute_labels()

    @patch("release_tool.release_creator.capture_command")
    def test_empty_version_raises(self, mock_capture: MagicMock, tmp_path: Path) -> None:
        mock_capture.side_effect = ["", "21"]
        creator = ReleaseCreator(make_config(), tmp_path, dry_run=True)
        with pytest.raises(ReleaseCreateError, match="no version"):
            creator._compute_labels()

    @patch("release_tool.release_creator.capture_command")
    def test_notes_label_defaults_to_shipping(
        self, mock_capture: MagicMock, tmp_path: Path
    ) -> None:
        """Matching note and tag formats produce the same shipping label."""
        label_capture(mock_capture)
        labels = ReleaseCreator(make_config(), tmp_path, dry_run=True)._compute_labels()
        assert labels.notes == labels.shipping == "1.0.0_22"

    @patch("release_tool.release_creator.capture_command")
    def test_notes_label_decoupled_from_commit_label(
        self, mock_capture: MagicMock, tmp_path: Path
    ) -> None:
        """notes_label_format keys the notes folder independently of the commit/tag label."""
        mock_capture.side_effect = ["1.0.0", "21"]
        config = make_config(label_format="{version}+{build}", notes_label_format="{build}")
        labels = ReleaseCreator(config, tmp_path, dry_run=True)._compute_labels()
        assert labels.shipping == "1.0.0+22"  # commit/tag label
        assert labels.notes == "22"  # notes-folder key


