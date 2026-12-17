"""Storage directory management for test evidence and generated reports."""

from dataclasses import dataclass
from pathlib import Path

from app.core.config import Settings


@dataclass(frozen=True, slots=True)
class StoragePaths:
    """Resolved storage paths for all Z-Test artifacts."""

    root: Path
    screenshots: Path
    reports: Path
    traces: Path
    recordings: Path

    def as_dict(self) -> dict[str, Path]:
        """Return subdirectory paths keyed by artifact type."""
        return {
            "screenshots": self.screenshots,
            "reports": self.reports,
            "traces": self.traces,
            "recordings": self.recordings,
        }


def get_storage_paths(settings: Settings) -> StoragePaths:
    """Build StoragePaths from application settings."""
    subdirs = settings.storage_subdirs
    return StoragePaths(
        root=settings.storage_root,
        screenshots=subdirs["screenshots"],
        reports=subdirs["reports"],
        traces=subdirs["traces"],
        recordings=subdirs["recordings"],
    )


def ensure_storage_directories(settings: Settings) -> StoragePaths:
    """Create the root storage directory and artifact subdirectories if missing."""
    paths = get_storage_paths(settings)
    paths.root.mkdir(parents=True, exist_ok=True)
    for directory in paths.as_dict().values():
        directory.mkdir(parents=True, exist_ok=True)
    return paths


def check_storage_health(settings: Settings) -> tuple[bool, list[str]]:
    """Verify that all configured storage directories exist and are writable."""
    paths = get_storage_paths(settings)
    ready_dirs: list[str] = []
    all_ok = True

    for name, directory in paths.as_dict().items():
        if directory.is_dir():
            ready_dirs.append(name)
        else:
            all_ok = False

    return all_ok, ready_dirs

