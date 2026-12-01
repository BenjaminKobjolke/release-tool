"""Formatting helpers for full-release orchestration."""

from .create_config import CreateConfig
from .release_labels import ReleaseLabels


def release_notes_prompt(config: CreateConfig, label: str) -> str:
    """Build the prompt that asks Codex to author the missing release notes."""
    return (
        f"Author ONLY {config.en_file} for release {label} following the "
        f"release-create-release-notes skill. Write it to "
        f"{config.notes_dir}/{label}/{config.en_file}. Do NOT translate "
        "and do NOT build — those are handled by the release script."
    )


def format_release_label(fmt: str, labels: ReleaseLabels) -> str:
    """Resolve a tag/title format against the combined shipping label."""
    return fmt.format(version=labels.shipping, build=labels.shipping, label=labels.shipping)
