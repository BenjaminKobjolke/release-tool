"""`release-tool npm` with the real npm CLI against registries on this computer.

No live publish is possible here: npm gets its own user config, which holds a token
for the loopback registry only, so npmjs would refuse any upload as not logged in.
"""

import base64
import hashlib
import io
import json
import shutil
import tarfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from npm_registry_stub import STAGE_ID, TOKEN, RegistryState, npm_registry

from release_tool.cli import main

pytestmark = pytest.mark.skipif(shutil.which("npm") is None, reason="needs the npm CLI")

SCRIPT = "node -e \"require('fs').appendFileSync('ran.txt','{0} ')\""


@pytest.fixture
def registry() -> Iterator[RegistryState]:
    with npm_registry() as state:
        yield state


@pytest.fixture
def decoy() -> Iterator[RegistryState]:
    """Where a wrong npm setting would send the package; must never be contacted."""
    with npm_registry() as state:
        yield state


@pytest.fixture
def project(
    tmp_path: Path,
    registry: RegistryState,
    decoy: RegistryState,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """A monorepo package in a folder cmd.exe would trip over, with hostile npm settings."""
    root = tmp_path / "R&D (100%) ünï"
    package = root / "packages" / "core"
    (package / "dist").mkdir(parents=True)
    (package / "dist" / "index.js").write_text("module.exports = 1\n", encoding="utf-8")
    (package / "notes.txt").write_text("not shipped", encoding="utf-8")
    _write_manifest(package)
    (root / "package.json").write_text(
        json.dumps({"name": "root", "private": True, "workspaces": ["packages/*"]}),
        encoding="utf-8",
    )
    _write_ini(root, "mode = direct")

    hostile = f"scope=@demo\n@demo:registry={decoy.url}\nregistry={decoy.url}\n"
    (package / ".npmrc").write_text(hostile, encoding="utf-8")
    userconfig = tmp_path / "user.npmrc"
    token = f"//{registry.url.removeprefix('http://')}:_authToken={TOKEN}\n"
    cache = f"cache={(tmp_path / 'cache').as_posix()}\n"
    userconfig.write_text(
        f"{hostile}{token}{cache}dry-run=true\nignore-scripts=true\nupdate-notifier=false\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("npm_config_userconfig", str(userconfig))
    monkeypatch.setenv("npm_config_dry_run", "true")
    monkeypatch.setenv("npm_config_@demo:registry", decoy.url)
    monkeypatch.setenv("NPM_CONFIG_TAG", "hijacked")
    return root


def _write_manifest(package: Path, **changes: object) -> None:
    manifest = {
        "name": "@demo/core",
        "version": "1.0.0",
        "main": "dist/index.js",
        "files": ["dist"],
        "scripts": {
            event: SCRIPT.format(event)
            for event in ("prepublishOnly", "prepack", "publish", "postpublish")
        },
        **changes,
    }
    (package / "package.json").write_text(json.dumps(manifest), encoding="utf-8")


def _write_ini(root: Path, *extra: str) -> None:
    lines = ["[Npm]", "package_dir = packages/core", "access = restricted", *extra]
    (root / "npm_release.ini").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _npm(project: Path, *args: str) -> int:
    return main(["npm", str(project / "npm_release.ini"), "--project-root", str(project), *args])


def test_rehearsal_uploads_exactly_the_inspected_package(
    project: Path, registry: RegistryState, decoy: RegistryState, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("INFO"):
        assert _npm(project, "--rehearse", registry.url) == 0

    (upload,) = registry.uploads
    assert (upload.name, upload.version, upload.tag) == ("@demo/core", "1.0.0", "latest")
    assert (upload.access, upload.staged) == ("restricted", False)
    with tarfile.open(fileobj=io.BytesIO(upload.tarball)) as tar:
        assert sorted(tar.getnames()) == ["package/dist/index.js", "package/package.json"]
    # What the operator was shown is what arrived.
    digest = base64.b64encode(hashlib.sha512(upload.tarball).digest()).decode()
    assert f"sha512-{digest}" in caplog.text
    assert "dist/index.js" in caplog.text
    ran = (project / "packages" / "core" / "ran.txt").read_text(encoding="utf-8")
    assert ran.split() == ["prepublishOnly", "prepack"]
    assert decoy.requests == []


def test_rehearsal_of_staging(
    project: Path, registry: RegistryState, caplog: pytest.LogCaptureFixture
) -> None:
    _write_ini(project, "tag = next")

    with caplog.at_level("INFO"):
        assert _npm(project, "--rehearse", registry.url) == 0

    (upload,) = registry.uploads
    assert (upload.staged, upload.tag) == (True, "next")
    assert registry.packages == {}
    assert f"npm stage approve {STAGE_ID} --registry={registry.url} --scope= " in caplog.text


def test_waiting_version_is_not_staged_again_under_another_tag(
    project: Path, registry: RegistryState, caplog: pytest.LogCaptureFixture
) -> None:
    waiting = {"packageName": "@demo/core", "version": "1.0.0", "tag": "latest", "shasum": "x"}
    registry.staged.append({**waiting, "id": STAGE_ID})
    _write_ini(project, "tag = next")

    assert _npm(project, "--rehearse", registry.url) == 1
    assert f"already staged under tag latest ({STAGE_ID})" in caplog.text
    assert registry.uploads == []


def test_package_without_latest_is_not_taken_for_a_new_one(
    project: Path, registry: RegistryState
) -> None:
    dist = {"shasum": "x", "tarball": f"{registry.url}x.tgz"}
    version = {"name": "@demo/core", "version": "0.1.0", "dist": dist}
    registry.packages["@demo/core"] = {
        "name": "@demo/core",
        "dist-tags": {"next": "0.1.0"},
        "versions": {"0.1.0": version},
    }

    assert _npm(project, "--rehearse", registry.url) == 1
    assert registry.uploads == []


def test_same_version_twice_and_older_latest_are_refused(
    project: Path, registry: RegistryState, caplog: pytest.LogCaptureFixture
) -> None:
    assert _npm(project, "--rehearse", registry.url) == 0
    assert _npm(project, "--rehearse", registry.url) == 1
    assert "1.0.0 is already on" in caplog.text

    _write_manifest(project / "packages" / "core", version="0.9.0")
    assert _npm(project, "--rehearse", registry.url) == 1
    assert "would move back" in caplog.text
    assert len(registry.uploads) == 1


def test_lost_answer_after_a_complete_upload_is_a_success(
    project: Path, registry: RegistryState
) -> None:
    registry.fail_after_store = True

    assert _npm(project, "--rehearse", registry.url) == 0
    assert [r for r in registry.requests if r.startswith("PUT ")] == ["PUT /@demo/core"]


def test_missing_login_stops_before_packing(
    project: Path, registry: RegistryState, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    empty = tmp_path / "empty.npmrc"
    empty.write_text(f"cache={(tmp_path / 'cache').as_posix()}\n", encoding="utf-8")
    monkeypatch.setenv("npm_config_userconfig", str(empty))

    assert _npm(project, "--rehearse", registry.url) == 1
    assert registry.uploads == []
    assert not (project / "packages" / "core" / "ran.txt").exists()
