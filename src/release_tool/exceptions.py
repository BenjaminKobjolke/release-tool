"""Custom exceptions for release tool."""


class ReleaseToolError(Exception):
    """Base exception for release tool errors."""


class ConfigurationError(ReleaseToolError):
    """Raised when configuration parsing fails."""


class FTPError(ReleaseToolError):
    """Raised when FTP operations fail."""


class PreSignError(ReleaseToolError):
    """Raised when pre-signing operations fail."""


class VersionExistsError(ReleaseToolError):
    """Raised when backup version folder already exists on remote."""


class ReleaseCreateError(ReleaseToolError):
    """Raised when a step of the `create` (full-release) workflow fails."""


class GitHubReleaseError(ReleaseToolError):
    """Raised when a GitHub Release operation fails."""


class MacPackageError(ReleaseToolError):
    """Raised when a macOS package cannot be signed, notarized, or verified."""


class IosReleaseError(ReleaseToolError):
    """Raised when a step of the `ios` release workflow fails or is refused."""


class NpmReleaseError(ReleaseToolError):
    """Raised when a step of the `npm` publish workflow fails or is refused."""
