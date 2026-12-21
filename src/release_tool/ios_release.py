"""The `ios` release workflow: checks, manifest lint, build, artifact inspection and delivery.

Each step is an argv list run without a shell. The workflow never stages, commits,
tags or pushes Git, never runs a publish bat, never starts another platform's build
and never auto-confirms: a real TestFlight upload is handed to apple-updater, which
asks for its own approval in the operator's terminal.
"""

import logging
import os
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .bat_runner import run_command
from .exceptions import IosReleaseError, ReleaseCreateError
from .ios_config import IosBuild, IosConfig, TestFlightMode

logger = logging.getLogger(__name__)

SH = "sh"
UPDATER = "apple-updater"
# Commands that must never come out of this workflow (asserted before every run).
FORBIDDEN_PROGRAMS = frozenset({"git", "cmd"})
FORBIDDEN_ARGS = frozenset(
    {
        "--yes",
        "-y",
        "--internal",
        "-allowProvisioningUpdates",
        "-allowProvisioningDeviceRegistration",
    }
)

# Inherited Flutter build inputs would bypass the controlled archive (the app's own
# gates refuse its capture defines too).
INHERITED_BUILD_INPUTS = (
    "DART_DEFINES",
    "FLUTTER_TARGET",
    "EXTRA_FRONT_END_OPTIONS",
    "EXTRA_GEN_SNAPSHOT_OPTIONS",
)
# Unattended contexts: an upload needs a person at an interactive terminal.
UNATTENDED = ("CI", "TICKETS_WATCHER_COMMAND_RUN")

Runner = Callable[[list[str], Path, bool], None]


@dataclass(frozen=True)
class IosRunOptions:
    """Per-run choices from the command line; None keeps the INI value."""

    updater_dir: Path
    profile: str | None
    dry_run: bool
    skip_checks: bool
    build: IosBuild | None = None
    testflight: TestFlightMode | None = None
    appstore: TestFlightMode | None = None


def updater_executable(updater_dir: Path) -> Path:
    """<updater>/.venv/bin/apple-updater, which must already exist inside that checkout."""
    exe = updater_dir / ".venv" / "bin" / UPDATER
    try:
        resolved = exe.resolve(strict=True)
    except OSError:
        raise IosReleaseError(
            f"{exe} is missing: prepare the apple-updater environment first (uv sync --frozen); "
            "a release never sets it up"
        ) from None
    if not os.access(resolved, os.X_OK) or not exe.is_file():
        raise IosReleaseError(f"{exe} is not an executable file")
    if not resolved.is_relative_to(updater_dir.resolve()):
        raise IosReleaseError(f"{exe} resolves outside the updater checkout")
    return exe


def _default_runner(cmd: list[str], cwd: Path, dry_run: bool) -> None:
    run_command(cmd, cwd, dry_run=dry_run)


class IosRelease:
    """Run the configured iOS steps in order and stop at the first failure."""

    def __init__(
        self,
        config: IosConfig,
        options: IosRunOptions,
        runner: Runner = _default_runner,
        clock: Callable[[], float] = time.time,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._config = config
        self._options = options
        self._runner = runner
        self._clock = clock
        self.run_id = (
            time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(clock())) + "-" + secrets.token_hex(4)
        )
        self.archive: Path | None = None
        self.build = options.build or config.build
        if options.appstore is not None and options.testflight is not None:
            raise IosReleaseError("choose either TestFlight or App Store")
        self.destination = "store" if options.appstore is not None else "testflight"
        self.delivery = options.appstore or options.testflight or config.testflight
        if self.delivery is not TestFlightMode.OFF and self.build is IosBuild.SIMULATOR:
            raise IosReleaseError("Delivery needs build = archive or none, not simulator")
        if self.delivery is TestFlightMode.UPLOAD:
            if options.dry_run:
                raise IosReleaseError("--dry-run cannot be combined with delivery = upload")
            if not options.profile:
                raise IosReleaseError("delivery = upload needs an apple-updater --profile")
            if self.build is not IosBuild.ARCHIVE:
                raise IosReleaseError(
                    "delivery = upload needs build = archive in the same run "
                    "(no older archive is ever sent)"
                )
        env = os.environ if environ is None else environ
        inherited = [k for k in INHERITED_BUILD_INPUTS if k in env]
        if inherited and self.build is not IosBuild.NONE:
            raise IosReleaseError(
                "unset inherited build inputs before an iOS build: " + ", ".join(inherited)
            )
        if self.delivery is TestFlightMode.UPLOAD:
            unattended = [k for k in UNATTENDED if env.get(k, "").strip() not in ("", "0", "false")]
            if unattended:
                raise IosReleaseError(
                    "delivery = upload is refused in unattended runs ("
                    + ", ".join(unattended)
                    + ")"
                )

    def run(self) -> None:
        """Execute every enabled step."""
        root = self._config.project_root
        if not self._options.skip_checks:
            for check in self._config.checks:
                self._step([SH, str(check)], root)
        # Lint is local and read-only, so it also runs during a dry run.
        self._updater(["lint", "--beta", str(self._config.beta_manifest)], always=True)
        if self._config.store_manifest is not None:
            self._updater(["lint", "--manifest", str(self._config.store_manifest)], always=True)

        if (
            self.destination == "store"
            and self._options.profile
            and self._config.store_manifest
            and self.build is IosBuild.ARCHIVE
            and self.delivery is not TestFlightMode.OFF
        ):
            metadata = [
                "store",
                "submission",
                "--profile",
                self._options.profile,
                "--manifest",
                str(self._config.store_manifest),
            ]
            if self.delivery is TestFlightMode.UPLOAD and not self._options.dry_run:
                metadata.append("--apply")
            self._updater(metadata)

        privacy = []
        manifest = self._config.store_manifest
        if self.destination == "store" and self.build is IosBuild.ARCHIVE and manifest:
            if manifest.with_name("privacy.json").is_file():
                privacy = ["store", "privacy", "--manifest", str(manifest)]
                self._updater([*privacy, "--lint"], always=True)
            else:
                logger.warning("App Privacy answers missing. Verify publication before App Review.")

        since = int(self._clock())
        if self.build is IosBuild.SIMULATOR:
            self._step([SH, str(self._config.build_script), "simulator"], root)
            self._step([SH, str(self._config.smoke_script), *self._config.smoke_devices], root)
            return
        if self.build is IosBuild.ARCHIVE:
            # This run's own archive: a fresh directory chosen here, never one given by a caller.
            self.archive = self._config.archive_dir / self.run_id / "Runner.xcarchive"
            self._step([SH, str(self._config.build_script), "archive", str(self.archive)], root)
        else:
            self.archive = self._latest_complete_archive()
            if self.archive is None:
                logger.info(
                    "build = none: no completed archive under %s; nothing to inspect",
                    self._config.archive_dir,
                )
                return
            logger.info(
                "build = none: inspecting the newest completed archive %s (diagnostic)",
                self.archive,
            )
        self._inspect(self.archive, since if self.build is IosBuild.ARCHIVE else None)
        if self.build is not IosBuild.ARCHIVE:
            # An earlier run's archive is for diagnostics only, never for a TestFlight step.
            logger.info("build = none: Delivery step skipped (needs this run's own archive)")
            return
        if privacy:
            privacy.extend(["--archive", str(self.archive)])
            self._updater([*privacy, "--lint"])
        if self.delivery is not TestFlightMode.OFF:
            self._upload(self.archive, since)
        if privacy and self.delivery is TestFlightMode.UPLOAD and self._options.profile:
            logger.info("Before App Review run store privacy --status")
            try:
                self._updater([*privacy, "--profile", self._options.profile, "--offer"])
            except IosReleaseError as exc:
                logger.warning("Binary delivered. Check privacy separately before review (%s)", exc)

    def _latest_complete_archive(self) -> Path | None:
        """Newest finished run (COMPLETE marker) for read-only inspection; uploads never use it."""
        root = self._config.archive_dir
        if not root.is_dir():
            return None
        runs = sorted(
            (
                d
                for d in root.iterdir()
                if d.is_dir() and not d.is_symlink() and (d / "COMPLETE").is_file()
            ),
            key=lambda d: d.name,
        )
        return runs[-1] / "Runner.xcarchive" if runs else None

    def _inspect(self, archive: Path, since: int | None) -> None:
        cmd = [
            "inspect-artifact",
            "--archive",
            str(archive),
            "--expect",
            str(self._config.expectations),
        ]
        if since is not None:
            cmd += ["--since", str(since)]
        if self._options.profile:
            # Pins the exact signing identity and per-target profiles; without it the
            # inspection is diagnostic only and can never support delivery.
            cmd += ["--profile", self._options.profile]
        self._updater(cmd)

    def _upload(self, archive: Path, since: int) -> None:
        cmd = [self.destination, "upload"]
        if self._options.profile:
            cmd += ["--profile", self._options.profile]
        cmd += [
            "--archive",
            str(archive),
            "--expect",
            str(self._config.expectations),
            "--since",
            str(since if self.build is IosBuild.ARCHIVE else 0),
        ]
        if self.delivery is TestFlightMode.DRY_RUN:
            cmd.append("--dry-run")
        if self.delivery is TestFlightMode.DRY_RUN and not self._options.profile:
            logger.info("Delivery dry run skipped: no apple-updater profile configured")
            return
        self._updater(cmd)

    def _updater(self, args: list[str], always: bool = False) -> None:
        # The prepared, locked environment's own entry point: `uv run` may create or sync an
        # environment even with --frozen --offline --no-sync, and PATH is never consulted.
        cmd = [str(updater_executable(self._options.updater_dir)), *args]
        self._step(cmd, self._config.project_root, always=always)

    def _step(self, cmd: list[str], cwd: Path, always: bool = False) -> None:
        _assert_allowed(cmd)
        try:
            self._runner(cmd, cwd, self._options.dry_run and not always)
        except ReleaseCreateError as e:
            raise IosReleaseError(str(e)) from e


def _assert_allowed(cmd: list[str]) -> None:
    if Path(cmd[0]).name in FORBIDDEN_PROGRAMS or FORBIDDEN_ARGS.intersection(cmd):
        raise IosReleaseError(f"Refusing forbidden command: {' '.join(cmd)}")
