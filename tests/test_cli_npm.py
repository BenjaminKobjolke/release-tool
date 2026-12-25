"""Tests for the `npm` subcommand's arguments and exit codes."""

from pathlib import Path

import pytest

from release_tool.cli import main
from release_tool.cli_npm import parse_npm_args
from release_tool.exceptions import NpmReleaseError


@pytest.fixture
def ini(tmp_path: Path) -> Path:
    path = tmp_path / "npm_release.ini"
    path.write_text("[Npm]\naccess = public\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("flag", ["--yes", "-y", "--internal"])
def test_refuses_approval_flags(flag: str, ini: Path) -> None:
    with pytest.raises(NpmReleaseError, match="not accepted"):
        parse_npm_args([str(ini), flag])
    assert main(["npm", str(ini), flag]) == 1


@pytest.mark.parametrize(
    "url",
    [
        "https://registry.npmjs.org/",
        "http://localhost:4873/",
        "http://127.0.0.1.evil.test:80/",
        "http://127.0.0.1:4873@evil.test/",
        "http://user:pw@127.0.0.1:4873/",
        "http://127.0.0.1:4873/path",
        "https://127.0.0.1:4873/",
        "http://127.0.0.1/",
    ],
)
def test_rehearsal_only_reaches_this_computer(url: str, ini: Path) -> None:
    with pytest.raises(NpmReleaseError, match="http://127.0.0.1:<port>/"):
        parse_npm_args([str(ini), "--rehearse", url])


def test_rehearsal_url_is_normalized(ini: Path) -> None:
    assert parse_npm_args([str(ini), "--rehearse", "http://127.0.0.1:4873"]).rehearse == (
        "http://127.0.0.1:4873/"
    )


def test_dry_run_and_rehearsal_exclude_each_other(ini: Path) -> None:
    with pytest.raises(SystemExit):
        parse_npm_args([str(ini), "--dry-run", "--rehearse", "http://127.0.0.1:4873/"])


def test_missing_config_and_package_are_configuration_errors(tmp_path: Path, ini: Path) -> None:
    assert main(["npm", str(tmp_path / "none.ini")]) == 2
    assert main(["npm", str(ini), "--project-root", str(tmp_path), "--dry-run"]) == 2
