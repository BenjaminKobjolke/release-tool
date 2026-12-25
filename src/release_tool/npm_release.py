"""The `npm` publish workflow: check, pack, inspect, ask, upload once, prove it arrived.

A published version can never be replaced, so nothing is uploaded that was not
inspected first, and an upload whose outcome is unclear is never repeated.
"""

import logging
import os
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .cli_support import confirm, unattended_variables
from .exceptions import NpmReleaseError
from .npm_config import NpmConfig, NpmMode
from .npm_package import (
    NPMJS,
    PREPUBLISH,
    NpmArtifact,
    PackageId,
    SourcePackage,
    inspect_tarball,
    read_package,
    tarball_integrity,
)
from .npm_preflight import NpmPreflight
from .npm_registry import TARBALL, NpmCli, NpmRegistry, Uploaded

logger = logging.getLogger(__name__)

# npmjs can need a while to show a new version; after a failed upload a short look is enough.
VERIFY_SECONDS = 5.0
VERIFY_TRIES = 24
VERIFY_TRIES_AFTER_ERROR = 3

RegistryFactory = Callable[[str, PackageId, Path], NpmRegistry]


@dataclass(frozen=True)
class NpmRunOptions:
    """Per-run choices from the command line."""

    dry_run: bool = False
    first_publish: bool = False
    rehearse: str | None = None


class NpmRelease:
    """Publish one package, or show what publishing it would do."""

    def __init__(
        self,
        config: NpmConfig,
        options: NpmRunOptions,
        cli: NpmCli | None = None,
        registry_factory: RegistryFactory | None = None,
        environ: Mapping[str, str] | None = None,
        interactive: Callable[[], bool] = lambda: sys.stdin.isatty(),
        confirm_fn: Callable[[str], bool] = confirm,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._config = config
        self._options = options
        self._environ = os.environ if environ is None else environ
        self._cli = cli or NpmCli(self._environ)
        self._registry_factory = registry_factory or (
            lambda url, package, cwd: NpmRegistry(self._cli, url, package, cwd)
        )
        self._interactive = interactive
        self._confirm = confirm_fn
        self._sleep = sleep

    def run(self) -> bool:
        """Run the workflow; False means the operator said no."""
        self._require_operator()
        source = read_package(self._config)
        package = source.id
        # Outside the project: npm reads no project .npmrc and sees no workspaces there.
        with tempfile.TemporaryDirectory(prefix="release-tool-npm-") as folder:
            work = Path(folder)
            registry = self._registry_factory(self._options.rehearse or NPMJS, package, work)
            preflight = NpmPreflight(
                registry,
                package,
                self._config,
                first_publish=self._options.first_publish,
                dry_run=self._options.dry_run,
            )
            preflight.run()
            artifact = self._pack(source, work)
            self._report(registry, package, artifact, preflight.account)

            if self._options.dry_run:
                if registry.upload(self._config, dry_run=True) != 0:
                    raise NpmReleaseError("npm's own dry run failed; see its output above")
                logger.info("[DRY RUN] Nothing was uploaded.")
                return True

            if not self._approved(registry, package, is_new=preflight.published is None):
                logger.info("Not published: declined.")
                return False
            preflight.run()
            self._require_unchanged(artifact)
            exit_code = registry.upload(self._config, dry_run=False)
            self._settle(registry, package, artifact, exit_code)
            return True

    def _require_operator(self) -> None:
        """Fail before any work when nobody could approve the upload."""
        if self._options.dry_run or self._options.rehearse:
            return
        unattended = unattended_variables(self._environ)
        if unattended:
            raise NpmReleaseError(
                f"Publishing to npm is refused in unattended runs ({', '.join(unattended)})"
            )
        if not self._interactive():
            raise NpmReleaseError("Publishing to npm needs a person at an interactive terminal")

    def _pack(self, source: SourcePackage, work: Path) -> NpmArtifact:
        """Pack with the project's own scripts; a dry run packs what is there."""
        folder = self._config.package_dir
        if self._options.dry_run:
            logger.info("[DRY RUN] Package scripts do not run; packing the files as they are.")
        elif source.has_prepublish:
            # `npm publish <folder>` runs it, `npm publish <file>` and `npm pack` do not.
            self._must_pass(["run", PREPUBLISH], folder)
        self._must_pass(
            [
                "pack",
                "--no-dry-run",
                # Explicit: a global ignore-scripts=true would silently ship a stale build.
                "--ignore-scripts" if self._options.dry_run else "--no-ignore-scripts",
            ],
            folder,
            {"npm_config_pack_destination": str(work)},
        )
        packed = list(work.glob("*.tgz"))
        if len(packed) != 1:
            raise NpmReleaseError(f"npm pack made {len(packed)} files instead of one")
        tarball = work / TARBALL
        try:
            packed[0].rename(tarball)
        except OSError as e:
            raise NpmReleaseError(f"Cannot use the packed file: {e}") from e
        return inspect_tarball(tarball, source.id, self._config)

    def _require_unchanged(self, artifact: NpmArtifact) -> None:
        try:
            integrity = tarball_integrity(artifact.path.read_bytes())
        except OSError as e:
            raise NpmReleaseError(f"Cannot read the packed file again: {e}") from e
        if integrity != artifact.integrity:
            raise NpmReleaseError("The packed file changed after it was inspected")

    def _must_pass(
        self, args: list[str], cwd: Path, extra_env: Mapping[str, str] | None = None
    ) -> None:
        exit_code = self._cli.stream(args, cwd, extra_env)
        if exit_code != 0:
            raise NpmReleaseError(f"npm {' '.join(args)} failed (exit {exit_code})")

    def _report(
        self,
        registry: NpmRegistry,
        package: PackageId,
        artifact: NpmArtifact,
        account: str | None,
    ) -> None:
        logger.info("Package:     %s", package.label)
        logger.info("Destination: %s", registry.url)
        logger.info("Account:     %s", account or "not logged in")
        logger.info("Mode:        %s", self._config.mode.value)
        logger.info("Access:      %s", self._config.access.value)
        logger.info("Tag:         %s", self._config.tag)
        logger.info("Content:     %d files, %d bytes packed", len(artifact.files), artifact.size)
        logger.info("Integrity:   %s", artifact.integrity)
        for file in artifact.files:
            logger.info("  %s", file)
        for warning in artifact.warnings:
            logger.warning(warning)

    def _approved(self, registry: NpmRegistry, package: PackageId, *, is_new: bool) -> bool:
        if registry.is_local:
            logger.info("Rehearsal on this computer: no approval needed.")
            return True
        verb, where = (
            ("Stage", "on") if self._config.mode is NpmMode.STAGE else ("Publish", "to")
        )
        new = " (NEW package)" if is_new else ""
        try:
            return self._confirm(
                f"{verb} {package.label}{new} {where} {registry.url} "
                f"as {self._config.access.value} with tag {self._config.tag}? [y/N]"
            )
        except EOFError:
            return False

    def _settle(
        self, registry: NpmRegistry, package: PackageId, artifact: NpmArtifact, exit_code: int
    ) -> None:
        """Believe the registry, not npm's exit code: a lost answer can hide a success."""
        staged = self._config.mode is NpmMode.STAGE
        expected = (artifact.shasum, self._config.tag) if staged else (artifact.integrity, None)
        found, lookup_error = self._find_upload(
            registry, VERIFY_TRIES if exit_code == 0 else VERIFY_TRIES_AFTER_ERROR
        )
        if found is None:
            look = registry.operator_command(
                f"stage list {package.name}" if staged else f"view {package.label}"
            )
            outcome = (
                "npm accepted the upload, but the registry does not show it yet. "
                "Do not publish again"
                if exit_code == 0
                else f"npm failed (exit {exit_code}) and the registry does not show the version"
            )
            raise NpmReleaseError(f"{outcome}. Check first with: {look}{lookup_error}")
        if (found.digest, found.tag) != expected:
            tag = f" or another tag than approved (it has tag {found.tag})" if staged else ""
            raise NpmReleaseError(
                f"{package.label} on {registry.url} has different content{tag}; "
                "it does not come from this run"
            )
        if exit_code != 0:
            logger.warning("npm reported an error, but the upload arrived complete.")
        self._announce(registry, package, found)

    def _find_upload(self, registry: NpmRegistry, tries: int) -> tuple[Uploaded | None, str]:
        lookup_error = ""
        for attempt in range(tries):
            if attempt:
                self._sleep(VERIFY_SECONDS)
            try:
                found = registry.uploaded(self._config)
            except NpmReleaseError as e:
                lookup_error = f" (last lookup: {e})"
                continue
            if found is not None:
                return found, ""
        return None, lookup_error

    def _announce(self, registry: NpmRegistry, package: PackageId, found: Uploaded) -> None:
        if self._config.mode is NpmMode.DIRECT:
            logger.info("Published %s to %s", package.label, registry.url)
            return
        logger.info("Staged %s. It waits for a maintainer's approval.", package.label)
        for action in ("download", "approve", "reject"):
            logger.info("  %s", registry.operator_command(f"stage {action} {found.stage_id}"))
        logger.info("Download it to inspect it. Approve and reject ask for 2FA.")
