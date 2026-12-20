"""CLI entry point for the macOS iOS release flow (`release-tool ios`)."""

import argparse
import logging
import os
from pathlib import Path

from .cli_support import guarded, setup_logging
from .exceptions import IosReleaseError
from .ios_config import IosBuild, IosConfig, TestFlightMode
from .ios_release import IosRelease, IosRunOptions

# Flags that mean "approve for me" in other commands; iOS refuses them by name
# so a copied launcher line fails loudly instead of being ignored.
INHERITED_APPROVALS = ("--yes", "-y", "--internal")


def parse_ios_args(args: list[str]) -> argparse.Namespace:
    """Parse arguments for the `ios` subcommand."""
    for flag in INHERITED_APPROVALS:
        if flag in args:
            raise IosReleaseError(
                f"{flag} is not accepted by `release-tool ios`: iOS never inherits "
                "automatic approvals; a TestFlight upload asks in the terminal"
            )
    parser = argparse.ArgumentParser(
        prog="release-tool ios",
        description="Check, build, inspect and (optionally) deliver an iOS build to TestFlight or App Store Connect",
    )
    parser.add_argument("config", type=Path, help="Path to the app's [IOS] INI")
    parser.add_argument("--project-root", type=Path, default=Path.cwd(), help="App root")
    parser.add_argument(
        "--updater-dir", type=Path, required=True, help="apple-appstore-app-updater checkout"
    )
    parser.add_argument("--profile", help="apple-updater operator profile (name or path)")
    parser.add_argument(
        "--build", choices=[b.value for b in IosBuild], help="Override the INI build step"
    )
    delivery = parser.add_mutually_exclusive_group()
    delivery.add_argument(
        "--testflight",
        choices=[m.value for m in TestFlightMode],
        help="Override the INI TestFlight step",
    )
    delivery.add_argument(
        "--appstore", choices=["dry-run", "upload"], help="Deliver an App Store eligible build"
    )
    parser.add_argument("--skip-checks", action="store_true", help="Skip analyze/test scripts")
    parser.add_argument("--dry-run", action="store_true", help="Log commands; only lint runs")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    return parser.parse_args(args)


def run_ios(args: list[str]) -> int:
    """Execute the `ios` workflow."""
    setup_logging("--verbose" in args)
    logger = logging.getLogger(__name__)

    def action() -> bool:
        parsed = parse_ios_args(args)
        project_root = parsed.project_root.resolve()
        updater_dir = parsed.updater_dir.resolve()
        if not (updater_dir / "pyproject.toml").is_file():
            raise IosReleaseError(f"--updater-dir is not an apple-updater checkout: {updater_dir}")
        config = IosConfig.from_ini_file(parsed.config.resolve(), project_root)
        options = IosRunOptions(
            updater_dir=updater_dir,
            profile=parsed.profile,
            dry_run=parsed.dry_run,
            skip_checks=parsed.skip_checks,
            build=IosBuild(parsed.build) if parsed.build else None,
            testflight=TestFlightMode(parsed.testflight) if parsed.testflight else None,
            appstore=TestFlightMode(parsed.appstore) if parsed.appstore else None,
        )
        # The updater runs in its own project environment, not release-tool's.
        os.environ.pop("VIRTUAL_ENV", None)
        IosRelease(config, options).run()
        return True

    return guarded(logger, action)
