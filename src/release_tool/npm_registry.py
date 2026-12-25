"""Every call to the npm CLI: its environment, its flags and its answers.

npm owns the protocol, login and 2FA (as `gh` does for GitHub Releases). What this
module adds is certainty about the destination: `--registry` alone loses against a
`@scope:registry` or `scope` in any .npmrc, so all of them are always pinned.
"""

import json
import logging
import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from .bat_runner import resolve_command
from .exceptions import NpmReleaseError
from .npm_config import LATEST_TAG, NpmAccess, NpmConfig, NpmMode
from .npm_package import NPMJS, PackageId

logger = logging.getLogger(__name__)

NPM = "npm"
NOT_FOUND = "E404"
# How npm words the registry's own 404. It uses the same code for an existing package
# without a matching version, which must never pass for a new package.
NAME_NOT_FOUND = "Not Found - GET "
STAGE_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
ENV_PREFIX = "npm_config_"
# Says where the login is; every other inherited setting could change the release.
KEPT_ENV = "npm_config_userconfig"
# Uploads name this file relative to the working folder, so no path ever reaches the
# command line that npm.cmd hands to cmd.exe, and no project .npmrc is read.
TARBALL = "package.tgz"

T = TypeVar("T")


class _NotFoundError(NpmReleaseError):
    """npm answered E404; `summary` says what was not found."""

    def __init__(self, command: str, summary: str) -> None:
        super().__init__(f"{command} failed: {summary}")
        self.summary = summary


@dataclass(frozen=True)
class Published:
    """The versions the registry already has."""

    versions: frozenset[str]
    latest: str


@dataclass(frozen=True)
class Uploaded:
    """Proof that a version arrived; tag and stage ID only when it waits for approval."""

    digest: str
    tag: str | None = None
    stage_id: str | None = None


def npm_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """Drop inherited npm settings: `npm_config_dry_run=true` alone fakes a success."""
    return {
        key: value
        for key, value in environ.items()
        if not key.lower().startswith(ENV_PREFIX) or key.lower() == KEPT_ENV
    }


class NpmCli:
    """Runs npm in a cleaned environment."""

    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self._env = npm_environment(os.environ if environ is None else environ)

    def version(self, cwd: Path) -> tuple[int, ...]:
        """The npm version as numbers; a folder's .npmrc can select another npm."""
        result = self.capture(["--version"], cwd)
        match = re.match(r"(\d+)\.(\d+)\.(\d+)", result.stdout.strip())
        if result.returncode != 0 or match is None:
            raise NpmReleaseError(f"npm --version failed: {_last_line(result.stderr)}")
        return tuple(int(part) for part in match.groups())

    def capture(self, args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        """Run a read-only npm command and return its output, whatever the exit code."""
        logger.debug("Running: npm %s", " ".join(args))
        try:
            return subprocess.run(
                resolve_command([NPM, *args]),
                cwd=cwd,
                env=self._env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as e:
            raise NpmReleaseError(f"Failed to start npm: {e}") from e

    def stream(
        self, args: Sequence[str], cwd: Path, extra_env: Mapping[str, str] | None = None
    ) -> int:
        """Run npm on the operator's terminal, where it can ask for 2FA."""
        logger.info("Running: npm %s", " ".join(args))
        try:
            return subprocess.run(
                resolve_command([NPM, *args]), cwd=cwd, env={**self._env, **(extra_env or {})}
            ).returncode
        except OSError as e:
            raise NpmReleaseError(f"Failed to start npm: {e}") from e


class NpmRegistry:
    """One package on one registry: what is there, and the upload."""

    def __init__(self, cli: NpmCli, url: str, package: PackageId, cwd: Path) -> None:
        self.url = url
        self._cli = cli
        self._package = package
        self._cwd = cwd
        self._destination = [
            f"--registry={url}",
            "--scope=",
            *([f"--{package.scope}:registry={url}"] if package.scope else []),
        ]
        self._flags = [
            *self._destination,
            # A cached answer could hide a newer version or a changed visibility.
            "--no-offline",
            "--no-prefer-offline",
            "--prefer-online",
            "--fetch-retries=0",
            "--no-force",
            *(["--noproxy=127.0.0.1"] if self.is_local else []),
        ]

    @property
    def is_local(self) -> bool:
        """True for a rehearsal: everything except npmjs is on this computer."""
        return self.url != NPMJS

    def operator_command(self, command: str) -> str:
        """A command to copy, which reaches this registry whatever .npmrc says."""
        return " ".join([NPM, command, *self._destination])

    def npm_version(self) -> tuple[int, ...]:
        """The version of the npm that will upload."""
        return self._cli.version(self._cwd)

    def account(self) -> str:
        """The logged-in npm user."""
        result = self._capture(["whoami"])
        account = result.stdout.strip()
        if result.returncode != 0 or not account:
            login = f"npm login --registry={self.url}" if self.is_local else "npm login"
            raise NpmReleaseError(
                f"npm is not logged in to {self.url} ({_last_line(result.stderr)}). Run: {login}"
            )
        return account

    def published(self) -> Published | None:
        """The package's versions, or None when the registry does not know the name."""
        # The tag is pinned: npm says "not found" for an existing package without the
        # default tag of .npmrc, and shows nothing for one without `latest`.
        try:
            data = self._view(self._package.name, "versions", "dist-tags", f"--tag={LATEST_TAG}")
        except _NotFoundError as e:
            if e.summary.startswith(NAME_NOT_FOUND):
                return None
            raise
        answer = _expect(dict, data, "package data")
        versions = answer.get("versions")
        if isinstance(versions, str):
            versions = [versions]  # how npm 11 returns a single version
        tags = _expect(dict, answer.get("dist-tags"), "dist-tags")
        return Published(
            versions=frozenset(
                _text(version, "version") for version in _expect(list, versions, "versions")
            ),
            latest=_text(tags.get(LATEST_TAG), "latest version"),
        )

    def visibility(self) -> NpmAccess:
        """Who can see the existing package now."""
        data = self._read(["access", "get", "status", self._package.name])
        status = _expect(dict, data, "visibility").get(self._package.name)
        if status == "public":
            return NpmAccess.PUBLIC
        if status in ("private", "restricted"):
            return NpmAccess.RESTRICTED
        raise NpmReleaseError(f"Unknown visibility of {self._package.name}: {status!r}")

    def staged(self) -> Uploaded | None:
        """This version, when it waits for approval."""
        data = self._read(["stage", "list", self._package.name])
        for entry in _expect(list, data, "stage list"):
            item = _expect(dict, entry, "stage list")
            found = (item.get("packageName"), item.get("version"))
            if found == (self._package.name, self._package.version):
                stage_id = _text(item.get("id"), "ID of the staged version")
                if not STAGE_ID.fullmatch(stage_id):  # the operator copies it into a shell
                    raise NpmReleaseError(f"The registry gave no valid stage ID: {stage_id!r}")
                return Uploaded(
                    digest=_text(item.get("shasum"), "shasum of the staged version"),
                    tag=_text(item.get("tag"), "tag of the staged version"),
                    stage_id=stage_id,
                )
        return None

    def uploaded(self, config: NpmConfig) -> Uploaded | None:
        """What the registry holds for this version, where `config` put it."""
        if config.mode is NpmMode.STAGE:
            return self.staged()
        try:
            digest = self._view(self._package.label, "dist.integrity")
        except _NotFoundError:
            return None
        return Uploaded(_text(digest, "integrity"))

    def upload(self, config: NpmConfig, *, dry_run: bool) -> int:
        """Send package.tgz from the working folder once; returns npm's exit code."""
        command = ["stage", "publish"] if config.mode is NpmMode.STAGE else ["publish"]
        return self._cli.stream(
            [
                *command,
                f"./{TARBALL}",
                "--ignore-scripts",
                "--dry-run" if dry_run else "--no-dry-run",
                f"--access={config.access.value}",
                f"--tag={config.tag}",
                *self._flags,
            ],
            self._cwd,
        )

    def _capture(self, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return self._cli.capture([*args, *self._flags], self._cwd)

    def _view(self, *args: str) -> object:
        data = self._read(["view", *args])
        if not isinstance(data, list):
            return data
        # npm 12 wraps the answer in a list.
        if len(data) != 1 or data[0] is None:
            raise NpmReleaseError(f"npm view {' '.join(args)} gave no usable answer")
        return data[0]

    def _read(self, args: Sequence[str]) -> object:
        """Parse a JSON answer; anything but a clear one is an error."""
        command = f"npm {' '.join(args)}"
        result = self._capture([*args, "--json"])
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError:
            data = None
        if result.returncode == 0:
            if data is None:
                raise NpmReleaseError(f"{command} gave no usable answer")
            return data
        error: Any = data.get("error") if isinstance(data, dict) else None
        if not isinstance(error, dict):
            error = {}
        summary = str(error.get("summary") or _last_line(result.stderr))
        if error.get("code") == NOT_FOUND:
            raise _NotFoundError(command, summary)
        raise NpmReleaseError(f"{command} failed: {summary}")


def _expect(kind: type[T], value: object, what: str) -> T:
    """Narrow one part of an answer, so a surprise stops the run instead of crashing it."""
    if not isinstance(value, kind):
        raise NpmReleaseError(f"The registry gave no usable {what}")
    return value


def _text(value: object, what: str) -> str:
    text = _expect(str, value, what)
    if not text:
        raise NpmReleaseError(f"The registry gave an empty {what}")
    return text


def _last_line(stderr: str) -> str:
    """The last useful line; npm always ends with where its log file is."""
    lines = [
        line.strip()
        for line in stderr.splitlines()
        if line.strip() and "complete log of this run" not in line
    ]
    return lines[-1] if lines else "no output"
