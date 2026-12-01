"""Full-release orchestration for the `create` subcommand.

Sequences the project's existing batch files, git, and (only when release notes
are missing) a headless Codex call. It does not reimplement build/version logic —
each step shells out through ``bat_runner``.
"""

import logging
from pathlib import Path

from .bat_runner import bat_command, capture_command, has_staged_changes, run_command
from .cli_support import confirm
from .create_config import CreateConfig
from .exceptions import ReleaseCreateError, ReleaseToolError
from .github_publisher import GitHubPublisher
from .release_labels import ReleaseLabels, VersionNameBump, bump_last_segment
from .tag_guard import conflict_mode, ensure_free_label
from .version_file import VersionFile

logger = logging.getLogger(__name__)

RELEASE_TYPE = "RELEASE"
INTERNAL_TYPE = "INTERNAL"


class ReleaseCreator:
    """Orchestrates the full-release workflow (mirrors ReleaseManager's shape)."""

    def __init__(
        self,
        config: CreateConfig,
        project_root: Path,
        dry_run: bool = False,
        version_file: VersionFile | None = None,
        assume_yes: bool = False,
        bump_if_tagged: bool = False,
    ) -> None:
        self.config = config
        self.root = project_root
        self.dry_run = dry_run
        self.version_file = version_file
        self.assume_yes = assume_yes
        self.bump_if_tagged = bump_if_tagged

    def create(self, internal: bool = False, keep_version_name: bool = False) -> bool:
        """Run the full release. Returns True on success."""
        bump_name = self.version_file is not None and not internal and not keep_version_name
        labels = self._compute_labels(bump_name=bump_name)
        logger.info(f"Next release label: {labels.shipping}")
        mode = conflict_mode(
            dry_run=self.dry_run, build_self_contained=self.config.build_self_contained,
            bump_if_tagged=self.bump_if_tagged, yes=self.assume_yes
        )

        def catch_up() -> str:
            nonlocal labels
            labels = self._catch_up(bump_name)
            return labels.shipping

        ensure_free_label(labels.shipping, self.root, mode, catch_up)

        if not internal:
            self._ensure_notes(labels.notes)

        self_contained = self.config.build_self_contained
        if not self_contained:
            self._run_bat(self.config.bats.build_increment)
        try:
            if labels.name_bump is not None:
                self._set_version_name(labels.name_bump.new)
            if not self.config.english_only and not self_contained:
                self._run_bat(self.config.bats.translate)
            self._run_bat(self.config.bats.build)
        # OSError too: the version-name write is real file I/O, and a failed
        # write must not skip the rollback below.
        except (ReleaseToolError, OSError):
            if labels.name_bump is not None and not self.dry_run:
                try:
                    self._set_version_name(labels.name_bump.old)
                except (ReleaseToolError, OSError):
                    logger.exception("Could not restore the version name")
            if not self_contained:
                logger.error("Build step failed; rolling back the version/build counter.")
                self._run_bat(self.config.bats.build_decrement)
            raise

        self._write_previous_version(labels.previous)
        self._maybe_publish(labels)
        if self._maybe_commit(labels.shipping, internal):
            self._maybe_github_release(labels, internal)
        return True

    def _run_bat(self, bat_path: str) -> None:
        run_command(bat_command(bat_path), self.root, self.dry_run)

    def _catch_up(self, bump_name: bool) -> ReleaseLabels:
        """Advance once for a taken tag and recompute the labels before notes/build."""
        self._run_bat(self.config.bats.build_increment)
        return self._compute_labels(bump_name=bump_name)

    def _confirm(self, prompt: str) -> bool:
        """Ask ``prompt``, or answer yes without reading stdin under --yes."""
        if self.assume_yes:
            logger.info(f"Auto-confirmed: {prompt} (--yes)")
            return True
        return confirm(prompt)

    def _compute_labels(self, bump_name: bool = True) -> ReleaseLabels:
        """Derive the previous (online) and shipping labels from version/build."""
        version_out = capture_command(bat_command(self.config.bats.version_get), self.root)

        # version_get may print a bare version ("1.0.0") or a full label
        # ("1.0.0_21"); strip a trailing build segment either way.
        version = version_out.rsplit("_", 1)[0].strip()
        if not version:
            raise ReleaseCreateError(f"version_get returned no version (output: {version_out!r})")

        if self.config.versioning == "semver":
            return self._semver_labels(version)
        return self._build_labels(version, bump_name)

    def _semver_labels(self, version: str) -> ReleaseLabels:
        """Semver mode: shipping = version with its last segment +1."""
        shipping = bump_last_segment(version, self.config.semver_patch_max)
        # semver has no build counter, so notes share the shipping version.
        return ReleaseLabels(previous=version, shipping=shipping, notes=shipping)

    def _build_labels(self, version: str, bump_name: bool = True) -> ReleaseLabels:
        """Build mode: shipping = version + (current build + 1)."""
        build_out = capture_command(bat_command(self.config.bats.build_get), self.root)
        try:
            build = int(build_out)
        except ValueError as e:
            raise ReleaseCreateError(
                f"build_get returned a non-integer build: {build_out!r}"
            ) from e
        name_bump = None
        shipping_version = version
        if bump_name and self.version_file is not None:
            shipping_version = bump_last_segment(version)
            current = self.version_file.read()
            if current.name != version:
                raise ReleaseCreateError(
                    f"version_get returned {version!r}, but {self.version_file.path} "
                    f"has {current.name!r}"
                )
            if current.build != build:
                raise ReleaseCreateError(
                    f"build_get returned {build}, but {self.version_file.path} has {current.build}"
                )
            name_bump = VersionNameBump(version, shipping_version)
        return ReleaseLabels(
            previous=self.config.label_format.format(version=version, build=build),
            shipping=self.config.label_format.format(version=shipping_version, build=build + 1),
            notes=self.config.notes_label_format.format(version=shipping_version, build=build + 1),
            name_bump=name_bump,
        )

    def _set_version_name(self, name: str) -> None:
        """Write a name through VersionFile, or describe the dry-run change."""
        assert self.version_file is not None
        if self.dry_run:
            logger.info(
                f"[DRY RUN] Would set the version name to {name} in {self.version_file.path}"
            )
        else:
            self.version_file.set_name(name)

    def _ensure_notes(self, label: str) -> None:
        """Ensure en.json exists for the shipping label; author via Codex if not."""
        en_path = self.root / self.config.notes_dir / label / self.config.en_file
        if en_path.exists():
            logger.info(f"Release notes present: {en_path}")
            return

        logger.info(
            f"Release notes missing for {label}; invoking Codex to author {self.config.en_file}."
        )
        run_command(
            [
                "codex",
                "exec",
                "--dangerously-bypass-approvals-and-sandbox",
                self._notes_prompt(label),
            ],
            self.root,
            self.dry_run,
            close_stdin=True,
        )
        if self.dry_run:
            return
        if not en_path.exists():
            raise ReleaseCreateError(
                f"Codex did not create {en_path}. Author it manually (or run "
                f"/release:create-release-notes) for {label}, then re-run."
            )

    def _notes_prompt(self, label: str) -> str:
        return (
            f"Author ONLY {self.config.en_file} for release {label} following the "
            f"release-create-release-notes skill. Write it to "
            f"{self.config.notes_dir}/{label}/{self.config.en_file}. Do NOT translate "
            f"and do NOT build — those are handled by the release script."
        )

    def _write_previous_version(self, previous: str) -> None:
        """Record the previous (online) version for the publish bat to read."""
        target = self.root / self.config.previous_version_file
        if self.dry_run:
            logger.info(f"[DRY RUN] Would write {previous!r} to {target}")
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"{previous}\n", encoding="utf-8")
        logger.info(f"Wrote previous version {previous!r} to {target}")

    def _maybe_publish(self, labels: ReleaseLabels) -> None:
        """Ask whether to publish each configured channel independently."""
        channels = self.config.effective_publish_channels()
        if not channels:
            logger.info("No publish bat configured; skipping publish.")
            return

        for channel in channels:
            prompt = f"Publish {labels.shipping} to {channel.name}? [y/N]"
            if self.dry_run:
                logger.info(f"[DRY RUN] Would prompt: {prompt}")
                self._run_bat(channel.bat)
                continue

            if not self._confirm(prompt):
                logger.info(f"Publish to {channel.name} declined by user.")
                continue
            self._run_bat(channel.bat)

    def _maybe_commit(self, label: str, internal: bool) -> bool:
        """Ask whether to commit, tag and push the release. Returns True if it ran —
        the GitHub Release gate depends on the tag having actually been pushed."""
        prompt = f"Commit, tag and push {label}? [y/N]"
        if self.dry_run:
            logger.info(f"[DRY RUN] Would prompt: {prompt}")
        else:
            try:
                confirmed = self._confirm(prompt)
            except (EOFError, TimeoutError):
                logger.info(
                    "Release was built and uploaded but was not committed, tagged, or pushed "
                    "because confirmation timed out."
                )
                return False
            if not confirmed:
                logger.info("Commit/tag/push declined by user.")
                return False

        release_type = INTERNAL_TYPE if internal else RELEASE_TYPE
        message = f"{release_type} ({self.config.scope}): {label}"
        # add -A so a freshly created release_notes/<label>/ folder is included.
        run_command(["git", "add", "-A"], self.root, self.dry_run)
        # Another session may already have committed the release files; tag and push anyway.
        if self.dry_run or has_staged_changes(self.root):
            run_command(["git", "commit", "-m", message], self.root, self.dry_run)
        else:
            logger.info(f"Nothing to commit for {label}; skipping git commit.")
        run_command(["git", "tag", label], self.root, self.dry_run)
        run_command(["git", "push"], self.root, self.dry_run)
        run_command(["git", "push", "origin", label], self.root, self.dry_run)
        return True

    def _maybe_github_release(self, labels: ReleaseLabels, internal: bool) -> None:
        """Ask whether to create/update the GitHub Release for the just-pushed tag."""
        cfg = self.config.github_release
        if cfg is None:
            logger.info("No GitHub Release configured; skipping.")
            return

        tag = self._format_label(cfg.tag_format, labels)
        title = self._format_label(cfg.title_format, labels)
        prompt = f"Create GitHub Release {tag}? [y/N]"
        if self.dry_run:
            logger.info(f"[DRY RUN] Would prompt: {prompt}")
        elif not self._confirm(prompt):
            logger.info("GitHub Release declined by user.")
            return

        # Asset paths take the same placeholders, for versioned artifact names.
        assets = [self.root / self._format_label(asset, labels) for asset in cfg.assets]
        notes_path = None
        if not internal:
            notes_path = self.root / self.config.notes_dir / labels.notes / self.config.en_file
            if not notes_path.exists():
                notes_path = None

        GitHubPublisher(cfg).publish(
            tag,
            assets,
            title=title,
            notes_json=notes_path,
            cwd=self.root,
            dry_run=self.dry_run,
        )

    @staticmethod
    def _format_label(fmt: str, labels: ReleaseLabels) -> str:
        """Resolve a tag/title format string against the shipping label.

        version/build/label all resolve to the same shipping string — ReleaseLabels
        does not retain the version and build parts separately once combined.
        """
        return fmt.format(version=labels.shipping, build=labels.shipping, label=labels.shipping)
