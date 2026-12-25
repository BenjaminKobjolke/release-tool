"""Tests for reading package.json and inspecting the packed .tgz."""

import base64
import hashlib
import io
import json
import tarfile
from pathlib import Path
from typing import Any

import pytest

from release_tool.exceptions import ConfigurationError, NpmReleaseError
from release_tool.npm_config import NpmAccess, NpmConfig, NpmMode
from release_tool.npm_package import PackageId, SourcePackage, inspect_tarball, read_package

CONFIG = NpmConfig(Path("."), NpmAccess.PUBLIC, NpmMode.STAGE, "latest")
MANIFEST: dict[str, Any] = {"name": "@demo/core", "version": "1.2.3"}


def _tarball(tmp_path: Path, manifest: dict[str, Any], *files: str) -> Path:
    path = tmp_path / "package.tgz"
    contents = {"package.json": json.dumps(manifest), **dict.fromkeys(files, "x")}
    with tarfile.open(path, "w:gz") as tar:
        for name, text in contents.items():
            info = tarfile.TarInfo(f"package/{name}")
            info.size = len(text)
            tar.addfile(info, io.BytesIO(text.encode()))
    return path


def _read(
    folder: Path,
    manifest: dict[str, Any],
    access: NpmAccess = NpmAccess.PUBLIC,
    tag: str = "latest",
) -> SourcePackage:
    (folder / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
    return read_package(NpmConfig(folder, access, NpmMode.STAGE, tag))


class TestReadPackage:
    def test_scope_and_label(self, tmp_path: Path) -> None:
        package = _read(tmp_path, MANIFEST).id

        assert package == PackageId("@demo/core", "1.2.3")
        assert package.scope == "@demo"
        assert package.label == "@demo/core@1.2.3"
        assert PackageId("plain", "1.0.0").scope is None

    def test_knows_whether_there_is_a_check_before_publishing(self, tmp_path: Path) -> None:
        assert not _read(tmp_path, {**MANIFEST, "scripts": {"prepack": "x"}}).has_prepublish
        assert _read(tmp_path, {**MANIFEST, "scripts": {"prepublishOnly": "x"}}).has_prepublish

    @pytest.mark.parametrize("raw", [None, b'{"name": "\xff"}'], ids=["missing", "not utf-8"])
    def test_unreadable_manifest(self, tmp_path: Path, raw: bytes | None) -> None:
        if raw is not None:
            (tmp_path / "package.json").write_bytes(raw)
        with pytest.raises(ConfigurationError, match="Cannot read"):
            read_package(NpmConfig(tmp_path, NpmAccess.PUBLIC, NpmMode.STAGE, "latest"))

    @pytest.mark.parametrize(
        ("change", "message"),
        [
            ({"private": True}, "private"),
            ({"name": None}, "name"),
            ({"name": "Bad Name"}, "name"),
            ({"name": "--registry=https://x.test"}, "name"),
            ({"version": "1.2"}, "version"),
            ({"version": "v1.2.3"}, "version"),
            ({"version": "1.2.3+build.5"}, "version"),
            ({"version": "1.2.3-beta.1"}, "prerelease"),
        ],
    )
    def test_refuses(self, tmp_path: Path, change: dict[str, Any], message: str) -> None:
        with pytest.raises(NpmReleaseError, match=message):
            _read(tmp_path, {**MANIFEST, **change})

    def test_prerelease_is_fine_under_its_own_tag(self, tmp_path: Path) -> None:
        package = _read(tmp_path, {**MANIFEST, "version": "2.0.0-rc.1"}, tag="next").id
        assert package.version == "2.0.0-rc.1"

    def test_unscoped_package_cannot_be_restricted(self, tmp_path: Path) -> None:
        with pytest.raises(NpmReleaseError, match="scoped"):
            _read(tmp_path, {"name": "plain", "version": "1.0.0"}, NpmAccess.RESTRICTED)


class TestInspectTarball:
    def test_describes_the_exact_bytes(self, tmp_path: Path) -> None:
        path = _tarball(tmp_path, {**MANIFEST, "main": "index.js"}, "index.js", "README.md")

        artifact = inspect_tarball(path, PackageId("@demo/core", "1.2.3"), CONFIG)

        raw = path.read_bytes()
        digest = base64.b64encode(hashlib.sha512(raw).digest()).decode()
        assert artifact.files == ("package.json", "index.js", "README.md")
        assert artifact.integrity == f"sha512-{digest}"
        assert artifact.shasum == hashlib.sha1(raw).hexdigest()
        assert artifact.size == len(raw)
        assert artifact.warnings == ()

    @pytest.mark.parametrize(
        ("change", "message"),
        [
            ({"version": "1.2.4"}, "1.2.4"),
            ({"name": "@demo/other"}, "@demo/other"),
            ({"tag": "latest"}, "'tag'"),
            ({"publishConfig": {"access": "restricted"}}, "publishConfig.access"),
            ({"publishConfig": {"tag": "beta"}}, "publishConfig.tag"),
            ({"publishConfig": {"registry": "https://x.test/"}}, "publishConfig.registry"),
            ({"publishConfig": {"@demo:registry": "https://x.test/"}}, "publishConfig.@demo"),
            ({"publishConfig": {"provenance": True}}, "publishConfig.provenance"),
            ({"publishConfig": []}, "publishConfig"),
            ({"dependencies": ["left-pad"]}, "dependencies"),
            ({"dependencies": {"a": "workspace:*"}}, "dependencies.a"),
            ({"peerDependencies": {"b": "file:../b"}}, "peerDependencies.b"),
            ({"optionalDependencies": {"c": "catalog:"}}, "optionalDependencies.c"),
        ],
    )
    def test_refuses_a_manifest_that_publishes_something_else(
        self, tmp_path: Path, change: dict[str, Any], message: str
    ) -> None:
        path = _tarball(tmp_path, {**MANIFEST, **change})
        with pytest.raises(NpmReleaseError, match=message):
            inspect_tarball(path, PackageId("@demo/core", "1.2.3"), CONFIG)

    def test_never_repeats_a_token_from_publish_config(self, tmp_path: Path) -> None:
        manifest = {**MANIFEST, "publishConfig": {"_authToken": "very-secret"}}
        with pytest.raises(NpmReleaseError, match="publishConfig._authToken") as error:
            inspect_tarball(_tarball(tmp_path, manifest), PackageId("@demo/core", "1.2.3"), CONFIG)
        assert "very-secret" not in str(error.value)

    def test_accepts_matching_publish_config_and_dev_dependencies(self, tmp_path: Path) -> None:
        manifest = {
            **MANIFEST,
            "publishConfig": {
                "access": "public",
                "tag": "latest",
                "registry": "https://registry.npmjs.org",
            },
            "dependencies": {"left-pad": "^1.3.0"},
            "devDependencies": {"tools": "workspace:*"},
        }
        inspect_tarball(_tarball(tmp_path, manifest), PackageId("@demo/core", "1.2.3"), CONFIG)

    @pytest.mark.parametrize(
        "name",
        [".env", "config/.env.production", "certs/signing.pfx", "id_rsa", "ftp_profiles.ini",
         "keys/AuthKey_1.p8", "nested/.npmrc"],
    )
    def test_refuses_secret_files(self, tmp_path: Path, name: str) -> None:
        path = _tarball(tmp_path, MANIFEST, name)
        with pytest.raises(NpmReleaseError, match="secret"):
            inspect_tarball(path, PackageId("@demo/core", "1.2.3"), CONFIG)

    def test_allows_env_templates(self, tmp_path: Path) -> None:
        path = _tarball(tmp_path, MANIFEST, ".env.example", "keyboard.js")
        inspect_tarball(path, PackageId("@demo/core", "1.2.3"), CONFIG)

    def test_warns_when_a_named_file_was_not_built(self, tmp_path: Path) -> None:
        manifest = {
            **MANIFEST,
            "main": "lib/index",
            "types": "dist/index.d.ts",
            "bin": {"demo": "bin/demo.js"},
            "exports": {
                ".": {"types": "./dist/index.d.ts", "default": "./dist/index.js"},
                "./icons/*": "./icons/*.svg",
                "./internal": None,
                "./package.json": "./package.json",
            },
        }
        path = _tarball(tmp_path, manifest, "lib/index.js", "bin/demo.js")

        artifact = inspect_tarball(path, PackageId("@demo/core", "1.2.3"), CONFIG)

        assert len(artifact.warnings) == 1
        assert "dist/index.d.ts, dist/index.js" in artifact.warnings[0]

    def test_broken_archive_is_an_error(self, tmp_path: Path) -> None:
        path = tmp_path / "package.tgz"
        path.write_bytes(b"not a tarball")
        with pytest.raises(NpmReleaseError, match="read"):
            inspect_tarball(path, PackageId("@demo/core", "1.2.3"), CONFIG)
