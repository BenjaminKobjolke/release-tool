"""Tests for semver labels in the full-release workflow."""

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

from release_tool.exceptions import ReleaseCreateError
from release_tool.release_creator import ReleaseCreator

pytestmark = pytest.mark.usefixtures(
    _mock_ensure_free_label.name,
    _mock_has_staged_changes.name,
)


class TestSemverLabels:
    @patch("release_tool.release_creator.capture_command")
    def test_semver_rolls_patch_to_next_minor(
        self, mock_capture: MagicMock, tmp_path: Path
    ) -> None:
        mock_capture.side_effect = ["1.7.13"]
        creator = ReleaseCreator(
            make_config(versioning="semver", semver_patch_max=10), tmp_path, dry_run=True
        )

        labels = creator._compute_labels()

        assert labels.previous == "1.7.13"
        assert labels.shipping == "1.8.0"
        assert labels.notes == "1.8.0"

    @patch("release_tool.release_creator.capture_command")
    def test_semver_bumps_last_segment(self, mock_capture: MagicMock, tmp_path: Path) -> None:
        mock_capture.side_effect = ["0.1.6"]  # build_get is never read in semver
        creator = ReleaseCreator(make_config(versioning="semver"), tmp_path, dry_run=True)
        labels = creator._compute_labels()
        assert labels.previous == "0.1.6"
        assert labels.shipping == "0.1.7"

    @patch("release_tool.release_creator.capture_command")
    def test_semver_non_numeric_last_segment_raises(
        self, mock_capture: MagicMock, tmp_path: Path
    ) -> None:
        mock_capture.side_effect = ["0.1.x"]
        creator = ReleaseCreator(make_config(versioning="semver"), tmp_path, dry_run=True)
        with pytest.raises(ReleaseCreateError, match="non-numeric last segment"):
            creator._compute_labels()

    @patch("builtins.input", side_effect=["y", "n"])  # publish yes, commit no
    @patch("release_tool.release_creator.run_command")
    @patch("release_tool.release_creator.capture_command")
    def test_semver_writes_previous_version_file(
        self,
        mock_capture: MagicMock,
        mock_run: MagicMock,
        mock_input: MagicMock,
        tmp_path: Path,
    ) -> None:
        mock_capture.side_effect = ["0.1.6"]
        prepare_notes(tmp_path, label="0.1.7")

        creator = ReleaseCreator(make_config(versioning="semver"), tmp_path, dry_run=False)
        creator.create(internal=False)

        prev_file = tmp_path / "tools" / "previous_version.txt"
        assert prev_file.read_text(encoding="utf-8").strip() == "0.1.6"
        # publish bat takes no args now — it reads the file itself.
        publish = next(c for c in ran(mock_run) if uses([c], "publish.bat"))
        assert publish == ["cmd", "/c", "call", str(Path("tools") / "publish.bat")]
