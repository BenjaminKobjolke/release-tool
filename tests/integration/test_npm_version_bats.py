"""The example npm version bats, as `create` with `versioning = semver` runs them."""

import json
import shutil
import sys
from pathlib import Path

import pytest

from release_tool.bat_runner import bat_command, capture_command, run_command
from release_tool.exceptions import ReleaseToolError

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("npm") is None,
    reason="Windows .bat files that need the npm CLI",
)

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
GET, INCREMENT, DECREMENT = (
    f"tools/npm_version_{action}.bat" for action in ("get", "increment", "decrement")
)


def _project(tmp_path: Path, version: str) -> Path:
    root = tmp_path / "R&D (100%) ünï"
    (root / "tools").mkdir(parents=True)
    for bat in EXAMPLES.glob("npm_version_*.bat"):
        shutil.copy(bat, root / "tools")
    package = {"name": "demo", "version": version}
    (root / "package.json").write_text(json.dumps(package), encoding="utf-8")
    lock = {**package, "lockfileVersion": 3, "packages": {"": package}}
    (root / "package-lock.json").write_text(json.dumps(lock), encoding="utf-8")
    return root


def _versions(root: Path) -> set[str]:
    lock = json.loads((root / "package-lock.json").read_text(encoding="utf-8"))
    printed = capture_command(bat_command(GET), root)
    return {printed, lock["version"], lock["packages"][""]["version"]}


def test_increment_and_decrement_cancel_out(tmp_path: Path) -> None:
    root = _project(tmp_path, "1.2.9")

    run_command(bat_command(INCREMENT), root)
    assert _versions(root) == {"1.2.10"}

    run_command(bat_command(DECREMENT), root)
    assert _versions(root) == {"1.2.9"}


def test_decrement_refuses_what_it_cannot_undo(tmp_path: Path) -> None:
    root = _project(tmp_path, "1.2.0")

    with pytest.raises(ReleaseToolError):
        run_command(bat_command(DECREMENT), root)
    assert _versions(root) == {"1.2.0"}

    (root / "package.json").unlink()
    with pytest.raises(ReleaseToolError):
        run_command(bat_command(DECREMENT), root)
