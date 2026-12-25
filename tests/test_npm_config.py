"""Tests for the `[Npm]` settings of the npm command."""

from pathlib import Path

import pytest

from release_tool.exceptions import ConfigurationError
from release_tool.npm_config import NpmAccess, NpmConfig, NpmMode


def _load(tmp_path: Path, text: str) -> NpmConfig:
    ini = tmp_path / "npm_release.ini"
    ini.write_text(text, encoding="utf-8")
    return NpmConfig.from_ini_file(ini, tmp_path)


def test_defaults_are_the_safe_choices(tmp_path: Path) -> None:
    config = _load(tmp_path, "[Npm]\naccess = restricted\n")

    assert config.package_dir == tmp_path.resolve()
    assert config.access is NpmAccess.RESTRICTED
    assert config.mode is NpmMode.STAGE
    assert config.tag == "latest"


def test_reads_every_key(tmp_path: Path) -> None:
    config = _load(
        tmp_path,
        "[Npm]\npackage_dir = packages/core\naccess = public\nmode = direct\ntag = next\n",
    )

    assert config.package_dir == tmp_path.resolve() / "packages" / "core"
    assert (config.access, config.mode, config.tag) == (NpmAccess.PUBLIC, NpmMode.DIRECT, "next")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[Npm]\nmode = stage\n", "'access' must be public | restricted"),
        ("[Npm]\naccess = everyone\n", "'access' must be public | restricted"),
        ("[Npm]\naccess = public\nmode = live\n", "'mode' must be stage | direct"),
        ("[Npm]\naccess = public\nacess = public\n", "Unknown \\[Npm\\] keys: acess"),
        ("[Npm]\naccess = public\nregistry = x\n", "Unknown \\[Npm\\] keys: registry"),
        ("[Npm]\naccess = public\nyes = true\n", "Unknown \\[Npm\\] keys: yes"),
        ("[Npm]\naccess = public\n[Release]\nscope = app\n", "must hold only \\[Npm\\]"),
        ("[Other]\naccess = public\n", "Missing \\[Npm\\] section"),
        ("[DEFAULT]\naccess = public\n[Npm]\n", "must hold only \\[Npm\\]"),
        ("[Npm]\naccess = public\npackage_dir = 100% done\n", "%%"),
    ],
)
def test_refuses_unclear_settings(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(ConfigurationError, match=message.replace("|", "\\|")):
        _load(tmp_path, text)


@pytest.mark.parametrize("tag", ["1.2.3", "v1", "x", "1.x", "a b", "next&calc", "--force", "@x"])
def test_refuses_tags_npm_would_misread(tmp_path: Path, tag: str) -> None:
    with pytest.raises(ConfigurationError, match="dist-tag"):
        _load(tmp_path, f"[Npm]\naccess = public\ntag = {tag}\n")
