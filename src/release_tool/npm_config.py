"""Configuration for the `npm` command (publish a package to npmjs).

There is no registry key on purpose: the destination is npmjs, and only the
`--rehearse` flag can replace it, with a registry on this computer.
"""

import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .exceptions import ConfigurationError
from .strict_ini import enum_value, load_strict_section

NPM_SECTION = "Npm"
ALLOWED_KEYS = frozenset({"package_dir", "access", "mode", "tag"})
LATEST_TAG = "latest"
# npm rejects a tag that reads as a version range (`v1`, `1.x`). The narrow character
# set also keeps the value harmless on the command line of npm.cmd.
TAG_PATTERN = re.compile(r"(?!v?[\dx.]+$)[a-z][a-z0-9._-]*", re.IGNORECASE)


class NpmAccess(Enum):
    """Who can see the package. The expected state, never a wish to change it."""

    PUBLIC = "public"
    RESTRICTED = "restricted"


class NpmMode(Enum):
    """`stage` waits on npmjs for a 2FA approval; `direct` is live at once."""

    STAGE = "stage"
    DIRECT = "direct"


@dataclass(frozen=True)
class NpmConfig:
    """Resolved [Npm] settings."""

    package_dir: Path
    access: NpmAccess
    mode: NpmMode
    tag: str

    @classmethod
    def from_ini_file(cls, path: Path, project_root: Path) -> "NpmConfig":
        """Load and validate the [Npm] section."""
        section = load_strict_section(path, NPM_SECTION, ALLOWED_KEYS)
        if section.parser.defaults():
            # Its keys would count as written in [Npm], also the required ones.
            raise ConfigurationError(f"{path} must hold only [{NPM_SECTION}], no [DEFAULT]")
        tag = section.get("tag", "").strip() or LATEST_TAG
        if not TAG_PATTERN.fullmatch(tag):
            raise ConfigurationError(f"[{NPM_SECTION}] 'tag' is not a valid dist-tag: {tag!r}")
        return cls(
            package_dir=project_root.resolve() / (section.get("package_dir", "").strip() or "."),
            # Required: npm's own default makes a new package public.
            access=enum_value(NpmAccess, section, "access"),
            mode=enum_value(NpmMode, section, "mode", NpmMode.STAGE),
            tag=tag,
        )
