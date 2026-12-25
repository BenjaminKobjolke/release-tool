"""Tests for the INI reader the `ios` and `npm` commands share."""

from pathlib import Path

import pytest

from release_tool.exceptions import ConfigurationError
from release_tool.strict_ini import load_strict_section


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "app.ini"
    path.write_text(text, encoding="utf-8")
    return path


def test_defaults_stay_allowed_for_known_keys(tmp_path: Path) -> None:
    path = _write(tmp_path, "[DEFAULT]\nscheme = app\n[IOS]\n")
    assert load_strict_section(path, "IOS", {"scheme"})["scheme"] == "app"

    path = _write(tmp_path, "[DEFAULT]\nyes = true\n[IOS]\n")
    with pytest.raises(ConfigurationError, match="Unknown \\[IOS\\] keys: yes"):
        load_strict_section(path, "IOS", {"scheme"})


def test_a_literal_percent_sign_is_explained(tmp_path: Path) -> None:
    path = _write(tmp_path, "[IOS]\nscheme = 100% app\n")
    with pytest.raises(ConfigurationError, match="Write a literal % as %%"):
        load_strict_section(path, "IOS", {"scheme"})
