"""Strict INI reading for commands whose settings decide what gets released.

A misspelt or copied key must stop the run instead of being ignored, so these
configs allow exactly one section and only the keys the command knows.
"""

import configparser
from collections.abc import Collection
from enum import Enum
from pathlib import Path
from typing import TypeVar

from .config import load_parser
from .exceptions import ConfigurationError

E = TypeVar("E", bound=Enum)


def load_strict_section(
    path: Path, name: str, allowed_keys: Collection[str]
) -> configparser.SectionProxy:
    """Return the only section of an INI file, refusing other sections and unknown keys."""
    parser = load_parser(path)
    if not parser.has_section(name):
        raise ConfigurationError(f"Missing [{name}] section in {path}")
    if parser.sections() != [name]:
        raise ConfigurationError(
            f"{path} must hold only [{name}]; it is not a release_create.ini"
        )
    section = parser[name]
    unknown = sorted(set(section) - set(allowed_keys))
    if unknown:
        raise ConfigurationError(f"Unknown [{name}] keys: {', '.join(unknown)}")
    try:
        dict(section)  # reads every value, which is when a bad % shows
    except configparser.InterpolationError as e:
        raise ConfigurationError(f"Write a literal % as %% in {path}: {e}") from e
    return section


def enum_value(
    kind: type[E], section: configparser.SectionProxy, key: str, default: E | None = None
) -> E:
    """Read one enum setting; without a default the key is required."""
    raw = section.get(key, "").strip()
    if not raw and default is not None:
        return default
    try:
        return kind(raw)
    except ValueError:
        allowed = " | ".join(str(member.value) for member in kind)
        raise ConfigurationError(
            f"[{section.name}] '{key}' must be {allowed}, got {raw!r}"
        ) from None
