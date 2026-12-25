"""CLI entry point for publishing an npm package (`release-tool npm`)."""

import argparse
import logging
import re
from pathlib import Path

from .cli_support import INHERITED_APPROVALS, guarded, setup_logging
from .exceptions import NpmReleaseError
from .npm_config import NpmConfig
from .npm_release import NpmRelease, NpmRunOptions

# The literal address only: a host name could resolve to another computer.
REHEARSAL_URL = re.compile(r"http://127\.0\.0\.1:\d{1,5}/?")


def parse_npm_args(args: list[str]) -> argparse.Namespace:
    """Parse arguments for the `npm` subcommand."""
    for flag in INHERITED_APPROVALS:
        if flag in args:
            raise NpmReleaseError(
                f"{flag} is not accepted by `release-tool npm`: a published version can never "
                "be replaced, so an upload always asks in the terminal"
            )
    parser = argparse.ArgumentParser(
        prog="release-tool npm",
        description="Pack, inspect and publish an npm package",
    )
    parser.add_argument("config", type=Path, help="Path to the [Npm] INI")
    parser.add_argument(
        "--project-root",
        type=Path,
        default=Path.cwd(),
        help="Folder package_dir resolves against (default: cwd)",
    )
    harmless = parser.add_mutually_exclusive_group()
    harmless.add_argument(
        "--dry-run",
        action="store_true",
        help="Pack and check without running package scripts or uploading",
    )
    harmless.add_argument(
        "--rehearse",
        metavar="URL",
        help="Run everything against a registry on this computer (http://127.0.0.1:<port>/)",
    )
    parser.add_argument(
        "--first-publish",
        action="store_true",
        help="Confirm that the package name is new on npmjs",
    )
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    parsed = parser.parse_args(args)
    if parsed.rehearse is not None:
        if not REHEARSAL_URL.fullmatch(parsed.rehearse):
            # The refused value is not repeated: a URL can hold a password.
            raise NpmReleaseError("--rehearse accepts only http://127.0.0.1:<port>/")
        parsed.rehearse = parsed.rehearse.rstrip("/") + "/"
    return parsed


def run_npm(args: list[str]) -> int:
    """Execute the `npm` workflow."""
    setup_logging("--verbose" in args)
    logger = logging.getLogger(__name__)

    def action() -> bool:
        parsed = parse_npm_args(args)
        config = NpmConfig.from_ini_file(parsed.config, parsed.project_root)
        options = NpmRunOptions(
            dry_run=parsed.dry_run,
            first_publish=parsed.first_publish,
            rehearse=parsed.rehearse,
        )
        return NpmRelease(config, options).run()

    return guarded(logger, action)
