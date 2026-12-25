"""Does npm and the registry allow this release?

Read-only. Runs before packing and again after the approval, because packing and
asking take time and someone else may release or change the package meanwhile.
"""

import logging
from collections.abc import Iterator

from .exceptions import NpmReleaseError
from .npm_config import LATEST_TAG, NpmConfig, NpmMode
from .npm_package import PackageId, version_key
from .npm_registry import NpmRegistry, Published

logger = logging.getLogger(__name__)

MIN_STAGE_NPM = (11, 15, 0)


class NpmPreflight:
    """Compares the planned release with the registry."""

    def __init__(
        self,
        registry: NpmRegistry,
        package: PackageId,
        config: NpmConfig,
        *,
        first_publish: bool,
        dry_run: bool,
    ) -> None:
        self._registry = registry
        self._package = package
        self._config = config
        self._first_publish = first_publish
        self._dry_run = dry_run
        self._npm_version: tuple[int, ...] | None = None
        self.account: str | None = None
        self.published: Published | None = None

    def run(self) -> None:
        """Name every problem at once; a dry run only warns about them."""
        problems: list[str] = []
        # In this order: the later checks use what the earlier ones read.
        for check in (self._npm, self._login, self._versions, self._visibility, self._staged):
            try:
                problems.extend(check())
            except NpmReleaseError as e:
                problems.append(str(e))
        if problems and not self._dry_run:
            raise NpmReleaseError("Not published:\n- " + "\n- ".join(problems))
        for problem in problems:
            logger.warning("[DRY RUN] A real run would stop: %s", problem)

    def _npm(self) -> Iterator[str]:
        if self._npm_version is not None:
            return
        self._npm_version = self._registry.npm_version()
        found = ".".join(map(str, self._npm_version))
        logger.info("Using npm %s", found)
        if self._config.mode is NpmMode.STAGE and self._npm_version < MIN_STAGE_NPM:
            yield (
                f"Staging needs npm 11.15.0 or newer, found {found}. "
                "Run: npm install --global npm@11"
            )

    def _login(self) -> Iterator[str]:
        before, self.account = self.account, self._registry.account()
        if before not in (None, self.account):
            yield f"the npm account changed from {before} to {self.account}"

    def _versions(self) -> Iterator[str]:
        self.published = self._registry.published()
        package = self._package
        if self.published is None:
            # An empty rehearsal registry knows no package, and has no public placeholder.
            if not self._registry.is_local:
                yield from self._new_name()
            return
        if self._first_publish:
            yield f"{package.name} already exists; drop --first-publish"
        latest = self.published.latest
        if package.version in self.published.versions:
            yield f"{package.version} is already on {self._registry.url}; raise the version"
        elif self._config.tag == LATEST_TAG and version_key(latest) > version_key(package.version):
            yield (
                f"{LATEST_TAG} would move back from {latest} to {package.version}; "
                "set another tag in [Npm]"
            )

    def _new_name(self) -> Iterator[str]:
        reason = f"{self._package.name} is not on npmjs, or this account cannot see it"
        if self._config.mode is NpmMode.STAGE:
            yield (
                f"{reason}. Staging a new name publishes a public 0.0.0-stage placeholder; "
                "publish the first version with mode = direct and --first-publish"
            )
        elif not self._first_publish:
            yield f"{reason}. For the first version of a new package add --first-publish"

    def _visibility(self) -> Iterator[str]:
        if self.published is None or self._package.scope is None or self._registry.is_local:
            return
        actual = self._registry.visibility()
        if actual is not self._config.access:
            yield (
                f"{self._package.name} is {actual.value} on the registry, but [Npm] says "
                f"access = {self._config.access.value}; publishing never changes that"
            )

    def _staged(self) -> Iterator[str]:
        # Without a login the registry shows no stages; that problem is already named.
        if self._config.mode is not NpmMode.STAGE or self.account is None:
            return
        waiting = self._registry.staged()
        if waiting is not None:
            yield (
                f"{self._package.label} is already staged under tag {waiting.tag} "
                f"({waiting.stage_id}); approve or reject it first"
            )
