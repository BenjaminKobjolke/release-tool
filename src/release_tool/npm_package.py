"""What is being published: package.json and the packed .tgz.

The .tgz itself is inspected instead of `npm pack --json`, whose format differs
between npm 11 and 12 and which lifecycle scripts can write into.
"""

import base64
import hashlib
import io
import json
import re
import tarfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from typing import Any

from .exceptions import ConfigurationError, NpmReleaseError
from .npm_config import LATEST_TAG, NpmAccess, NpmConfig

NPMJS = "https://registry.npmjs.org/"
MANIFEST = "package.json"
PREPUBLISH = "prepublishOnly"

# Both patterns admit no shell characters: the values reach npm.cmd's command line.
NAME_PATTERN = re.compile(r"(@[a-z0-9~][a-z0-9._~-]*/)?[a-z0-9~][a-z0-9._~-]*")
_NUMBER = r"(?:0|[1-9]\d*)"
_PRERELEASE = r"(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
# No `+build`: npm drops it, so the registry would show another version than package.json.
VERSION_PATTERN = re.compile(
    rf"({_NUMBER})\.({_NUMBER})\.({_NUMBER})(-{_PRERELEASE}(?:\.{_PRERELEASE})*)?"
)

INSTALLED_DEPENDENCIES = ("dependencies", "optionalDependencies", "peerDependencies")
LOCAL_SPECS = ("workspace:", "file:", "link:", "portal:", "catalog:")

SECRET_FILES = (
    ".env",
    ".env.*",
    ".npmrc",
    "*.pem",
    "*.p8",
    "*.p12",
    "*.pfx",
    "id_rsa",
    "id_ed25519",
    "ftp_profiles.ini",
    "signing_profiles.ini",
    "mac_signing.ini",
)
ENV_TEMPLATES = (".env.example", ".env.sample", ".env.template")
# What Node or TypeScript may add to an entry point written without an extension.
ENTRY_SUFFIXES = ("", ".js", ".json", ".node", ".d.ts", "/index.js", "/index.d.ts")


@dataclass(frozen=True)
class PackageId:
    """The name and version a release is about."""

    name: str
    version: str

    @property
    def label(self) -> str:
        return f"{self.name}@{self.version}"

    @property
    def scope(self) -> str | None:
        return self.name.split("/")[0] if self.name.startswith("@") else None


@dataclass(frozen=True)
class SourcePackage:
    """What package.json in the project says before packing."""

    id: PackageId
    has_prepublish: bool


@dataclass(frozen=True)
class NpmArtifact:
    """The inspected .tgz: exactly these bytes get approved and uploaded."""

    path: Path
    files: tuple[str, ...]
    size: int
    integrity: str
    shasum: str
    warnings: tuple[str, ...]


def version_key(version: str) -> tuple[int, int, int, bool]:
    """Order versions; prereleases of one version count as equal to each other."""
    match = VERSION_PATTERN.fullmatch(version)
    if match is None:
        raise NpmReleaseError(f"Not a semver version: {version!r}")
    major, minor, patch, prerelease = match.groups()
    return int(major), int(minor), int(patch), prerelease is None


def tarball_integrity(raw: bytes) -> str:
    """The sha512 npm and the registry use to identify a tarball."""
    return f"sha512-{base64.b64encode(hashlib.sha512(raw).digest()).decode()}"


def read_package(config: NpmConfig) -> SourcePackage:
    """Read the package.json of the package to publish."""
    path = config.package_dir / MANIFEST
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigurationError(f"Cannot read {path}: {e}") from e
    manifest = _manifest(text, str(path))
    return SourcePackage(
        id=_package_id(manifest, config),
        has_prepublish=PREPUBLISH in _object(manifest, "scripts"),
    )


def _package_id(manifest: Mapping[str, Any], config: NpmConfig) -> PackageId:
    """Validate name and version, refusing what could not be published as configured."""
    if manifest.get("private"):
        raise NpmReleaseError('package.json says "private": true; npm will not publish it')
    name, version = manifest.get("name"), manifest.get("version")
    if not isinstance(name, str) or not NAME_PATTERN.fullmatch(name):
        raise NpmReleaseError(f"package.json has no valid package name: {name!r}")
    if not isinstance(version, str) or not VERSION_PATTERN.fullmatch(version):
        raise NpmReleaseError(
            f"package.json version must be plain semver like 1.2.3 (no +build): {version!r}"
        )
    package = PackageId(name, version)
    if config.tag == LATEST_TAG and not version_key(version)[-1]:
        raise NpmReleaseError(
            f"{version} is a prerelease; set another tag than {LATEST_TAG} in [Npm], such as next"
        )
    if package.scope is None and config.access is NpmAccess.RESTRICTED:
        raise NpmReleaseError(f"Only scoped packages (@scope/{name}) can be restricted")
    return package


def inspect_tarball(path: Path, expected: PackageId, config: NpmConfig) -> NpmArtifact:
    """Check the packed files and manifest; nothing is extracted to disk."""
    try:
        raw = path.read_bytes()
        # From memory: what is hashed and what is inspected must be the same bytes.
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
            # npm puts everything under one `package/` folder.
            files = tuple(m.name.partition("/")[2] for m in tar if m.isfile())
            member = tar.extractfile(f"package/{MANIFEST}")
            assert member is not None  # a regular file, or KeyError above
            manifest = _manifest(member.read().decode("utf-8-sig"), f"{path.name}/{MANIFEST}")
    except (OSError, KeyError, EOFError, tarfile.TarError, UnicodeDecodeError) as e:
        raise NpmReleaseError(f"Cannot read the packed {path.name}: {e}") from e

    packed = _package_id(manifest, config)
    if packed != expected:
        raise NpmReleaseError(f"Packing changed the package: {expected.label} -> {packed.label}")
    _check_publish_settings(manifest, config)
    _check_dependencies(manifest)
    secrets = [name for name in files if _is_secret(name)]
    if secrets:
        raise NpmReleaseError(
            "The package contains files that usually hold a secret: "
            f"{', '.join(secrets)}. Leave them out with \"files\" in package.json."
        )
    return NpmArtifact(
        path=path,
        files=files,
        size=len(raw),
        integrity=tarball_integrity(raw),
        shasum=hashlib.sha1(raw, usedforsecurity=False).hexdigest(),
        warnings=tuple(_entry_point_warnings(manifest, files)),
    )


def _manifest(text: str, source: str) -> dict[str, Any]:
    try:
        manifest = json.loads(text)
    except json.JSONDecodeError as e:
        raise NpmReleaseError(f"{source} is not valid JSON: {e}") from e
    if not isinstance(manifest, dict):
        raise NpmReleaseError(f"{source} is not a JSON object")
    return manifest


def _object(manifest: Mapping[str, Any], key: str) -> dict[str, Any]:
    """An optional object from package.json."""
    value = manifest.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise NpmReleaseError(f"{key} in package.json is not an object")
    return value


def _check_publish_settings(manifest: Mapping[str, Any], config: NpmConfig) -> None:
    """Refuse package.json settings that npm would obey instead of the INI."""
    if "tag" in manifest:
        # npm uploads under this tag even when --tag says otherwise.
        raise NpmReleaseError("Remove the top-level 'tag' from package.json; it overrides [Npm]")
    expected = {"access": config.access.value, "tag": config.tag, "registry": NPMJS}
    for key, value in _object(manifest, "publishConfig").items():
        # npm accepts the npmjs URL with and without the last slash.
        actual = f"{str(value).rstrip('/')}/" if key == "registry" else value
        if key not in expected or actual != expected[key]:
            # Without the value: it could be a token.
            raise NpmReleaseError(
                f"publishConfig.{key} in package.json does not match [Npm]; "
                "only an equal access, tag or registry may stay there"
            )


def _check_dependencies(manifest: Mapping[str, Any]) -> None:
    """Refuse dependency specs that only work inside this checkout."""
    for group in INSTALLED_DEPENDENCIES:
        for name, spec in _object(manifest, group).items():
            if str(spec).startswith(LOCAL_SPECS):
                raise NpmReleaseError(
                    f"{group}.{name} = {spec!r} cannot be installed from a registry"
                )


def _is_secret(name: str) -> bool:
    base = PurePosixPath(name).name.lower()
    return base not in ENV_TEMPLATES and any(fnmatch(base, pattern) for pattern in SECRET_FILES)


def _entry_point_warnings(manifest: Mapping[str, Any], files: tuple[str, ...]) -> Iterator[str]:
    """Hint at a forgotten build. Only a hint: `npm init` writes a `main` nobody needs."""
    fields = ("main", "module", "types", "typings", "bin", "exports")
    named = {path for field in fields for path in _literal_paths(manifest.get(field))}
    missing = sorted(
        path for path in named if not any(path + suffix in files for suffix in ENTRY_SUFFIXES)
    )
    if missing:
        yield (
            f"package.json names files that are not in the package: {', '.join(missing)}. "
            "Was it built?"
        )


def _literal_paths(value: object) -> Iterator[str]:
    """Paths without a `*` pattern; lists are skipped because their entries are fallbacks."""
    if isinstance(value, str) and "*" not in value:
        yield value.removeprefix("./").rstrip("/")
    elif isinstance(value, dict):
        for child in value.values():
            yield from _literal_paths(child)
