"""Configuration for the `ios` command (macOS iOS release flow).

The [IOS] section only names app-relative inputs and step defaults. Anything that
would publish, auto-confirm or touch Git is not a key here: unknown keys are refused
so a value copied from release_create.ini can never switch such behaviour on.
"""

import configparser
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TypeVar

from .config import load_parser
from .exceptions import ConfigurationError

IOS_SECTION = "IOS"
E = TypeVar("E", bound=Enum)


class IosBuild(Enum):
    """What the build step produces."""

    NONE = "none"
    SIMULATOR = "simulator"
    ARCHIVE = "archive"


class TestFlightMode(Enum):
    """How far the TestFlight step goes; `upload` still needs the updater's own approval."""

    __test__ = False

    OFF = "off"
    DRY_RUN = "dry-run"
    UPLOAD = "upload"


ALLOWED_KEYS = frozenset(
    {
        "beta_manifest",
        "store_manifest",
        "expectations",
        "checks",
        "build",
        "smoke_devices",
        "testflight",
        "build_script",
        "smoke_script",
        "archive_path",
    }
)
DEFAULT_CHECKS = (
    "tools/analyze_code.sh",
    "tools/check_translation_keys.sh",
    "tools/tests_unit_tests.sh",
)
DEFAULT_BUILD_SCRIPT = "tools/build_ios.sh"
DEFAULT_SMOKE_SCRIPT = "tools/ios/smoke_simulator.sh"
DEFAULT_ARCHIVE = "build/ios/archive/Runner.xcarchive"


@dataclass(frozen=True)
class IosConfig:
    """Resolved [IOS] settings; every path is absolute and inside the project root."""

    project_root: Path
    beta_manifest: Path
    store_manifest: Path | None
    expectations: Path
    checks: tuple[Path, ...]
    build: IosBuild
    smoke_devices: tuple[str, ...]
    testflight: TestFlightMode
    build_script: Path
    smoke_script: Path
    archive_path: Path

    @classmethod
    def from_ini_file(cls, path: Path, project_root: Path) -> "IosConfig":
        """Load and validate the [IOS] section of an app's INI file."""
        parser = load_parser(path)
        if not parser.has_section(IOS_SECTION):
            raise ConfigurationError(f"Missing [{IOS_SECTION}] section in {path}")
        if parser.sections() != [IOS_SECTION]:
            raise ConfigurationError(
                f"{path} must hold only [{IOS_SECTION}]; it is not a release_create.ini"
            )
        section = parser[IOS_SECTION]
        unknown = sorted(set(section) - ALLOWED_KEYS)
        if unknown:
            raise ConfigurationError(f"Unknown [{IOS_SECTION}] keys: {', '.join(unknown)}")
        root = project_root.resolve()

        def file(key: str, default: str | None = None, required: bool = True) -> Path | None:
            raw = section.get(key, default or "").strip()
            if not raw:
                if required:
                    raise ConfigurationError(f"[{IOS_SECTION}] '{key}' is required")
                return None
            resolved = _inside(root, raw, key)
            if not resolved.is_file():
                raise ConfigurationError(f"[{IOS_SECTION}] '{key}' not found: {resolved}")
            return resolved

        checks_raw = section.get("checks")
        check_names = DEFAULT_CHECKS if checks_raw is None else tuple(_split(checks_raw))
        build = _enum(IosBuild, section, "build", IosBuild.ARCHIVE)
        devices = tuple(_split(section.get("smoke_devices", "")))
        if build is IosBuild.SIMULATOR and not devices:
            raise ConfigurationError("build = simulator needs smoke_devices")
        beta = file("beta_manifest")
        expectations = file("expectations")
        build_script = file("build_script", DEFAULT_BUILD_SCRIPT)
        smoke_script = file("smoke_script", DEFAULT_SMOKE_SCRIPT)
        assert beta and expectations and build_script and smoke_script  # required above
        build_script = _script(build_script, "build_script")
        smoke_script = _script(smoke_script, "smoke_script")
        return cls(
            project_root=root,
            beta_manifest=beta,
            store_manifest=file("store_manifest", required=False),
            expectations=expectations,
            checks=tuple(_checked(root, name) for name in check_names),
            build=build,
            smoke_devices=devices,
            testflight=_enum(TestFlightMode, section, "testflight", TestFlightMode.DRY_RUN),
            build_script=build_script,
            smoke_script=smoke_script,
            archive_path=_inside(
                root, section.get("archive_path", DEFAULT_ARCHIVE), "archive_path"
            ),
        )


def _split(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


def _inside(root: Path, raw: str, key: str) -> Path:
    """Resolve an app-relative path and refuse one that leaves the project root."""
    candidate = Path(raw.strip())
    if candidate.is_absolute():
        raise ConfigurationError(f"[{IOS_SECTION}] '{key}' must be relative to the app root")
    resolved = (root / candidate).resolve()
    if not resolved.is_relative_to(root):
        raise ConfigurationError(f"[{IOS_SECTION}] '{key}' leaves the app root: {raw}")
    return resolved


# Script names that point at publishing or another platform's release; an iOS
# step must never run them, whatever the INI says.
FORBIDDEN_SCRIPT_WORDS = (
    "release_create",
    "build_release",
    "publish",
    "deploy",
    "upload",
    "android",
    "windows",
    "website",
    "ftp",
    "push",
)


def _script(resolved: Path, key: str) -> Path:
    """Only shell scripts, and none whose name points at publishing or another platform."""
    name = resolved.name.lower()
    if resolved.suffix != ".sh":
        raise ConfigurationError(f"[{IOS_SECTION}] '{key}' must be a .sh script: {resolved.name}")
    if any(word in name for word in FORBIDDEN_SCRIPT_WORDS):
        raise ConfigurationError(
            f"[{IOS_SECTION}] '{key}' may not run {resolved.name} from the iOS flow"
        )
    return resolved


def _checked(root: Path, name: str) -> Path:
    resolved = _inside(root, name, "checks")
    if not resolved.is_file():
        raise ConfigurationError(f"[{IOS_SECTION}] check script not found: {resolved}")
    return _script(resolved, "checks")


def _enum(kind: type[E], section: configparser.SectionProxy, key: str, default: E) -> E:
    raw = section.get(key, "").strip()
    if not raw:
        return default
    try:
        return kind(raw)
    except ValueError:
        allowed = " | ".join(str(member.value) for member in kind)
        raise ConfigurationError(
            f"[{IOS_SECTION}] '{key}' must be {allowed}, got {raw!r}"
        ) from None
