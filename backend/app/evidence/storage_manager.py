"""Scoped artifact filesystem storage manager with traversal prevention, SHA-256 checksums, and quotas."""

import hashlib
import os
from pathlib import Path
import re
import shutil
import uuid

from app.core.config import Settings
from app.core.exceptions import EvidenceQuotaExceededError, NotFoundError, ValidationError
from app.core.storage import ensure_storage_directories

_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9._-]+")


class ArtifactStorageManager:
    """Manages execution-scoped artifact paths, atomic writes, checksums, and quota limits."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        ensure_storage_directories(settings)

    @staticmethod
    def safe_segment(raw: str, *, fallback: str = "default") -> str:
        """Sanitize an identifier into a flat safe directory/file segment without separators."""
        cleaned = _SAFE_SEGMENT_RE.sub("_", str(raw or "").strip()).strip("._")
        if not cleaned or ".." in cleaned:
            return fallback
        return cleaned[:64]

    @property
    def storage_root(self) -> Path:
        return self.settings.storage_root.resolve()

    @property
    def evidence_root(self) -> Path:
        target = (self.storage_root / "evidence").resolve()
        target.mkdir(parents=True, exist_ok=True)
        return target

    def execution_dir(self, *, application_id: str, execution_id: str) -> Path:
        """Return traversal-safe execution artifact directory inside storage/evidence."""
        app_seg = self.safe_segment(application_id, fallback="app")
        exec_seg = self.safe_segment(execution_id, fallback="exec")
        target = (self.evidence_root / app_seg / exec_seg).resolve()
        if not target.is_relative_to(self.evidence_root):
            raise ValidationError("Evidence directory escapes configured evidence root.")
        target.mkdir(parents=True, exist_ok=True)
        return target

    def resolve_safe_path(self, relative_path: str) -> Path:
        """Resolve a persisted relative path strictly inside storage_root."""
        if not relative_path or ".." in Path(relative_path).parts or Path(relative_path).is_absolute():
            raise ValidationError("Invalid relative artifact path.")
        target = (self.storage_root / relative_path).resolve()
        if not target.is_relative_to(self.storage_root):
            raise ValidationError("Artifact path escapes configured storage root.")
        return target

    def relative_to_root(self, full_path: Path) -> str:
        """Return POSIX-normalized relative path inside storage_root."""
        resolved = full_path.resolve()
        if not resolved.is_relative_to(self.storage_root):
            raise ValidationError("Artifact path escapes configured storage root.")
        return resolved.relative_to(self.storage_root).as_posix()

    @staticmethod
    def sha256_file(file_path: Path) -> str:
        digest = hashlib.sha256()
        with file_path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def sha256_bytes(payload: bytes) -> str:
        return hashlib.sha256(payload).hexdigest()

    def max_artifact_bytes(self) -> int:
        return int(self.settings.EVIDENCE_MAX_ARTIFACT_MB * 1024 * 1024)

    def max_execution_bytes(self) -> int:
        return int(self.settings.EVIDENCE_MAX_EXECUTION_MB * 1024 * 1024)

    def max_total_storage_bytes(self) -> int:
        return int(self.settings.EVIDENCE_MAX_TOTAL_STORAGE_MB * 1024 * 1024)

    def total_directory_bytes(self, root: Path | None = None) -> int:
        """Compute current disk bytes used inside evidence/storage directories safely."""
        target = (root or self.evidence_root).resolve()
        if not target.exists():
            return 0
        total = 0
        for item in target.rglob("*"):
            try:
                if item.is_file():
                    total += item.stat().st_size
            except OSError:
                continue
        return total

    def check_quotas(
        self,
        *,
        incoming_bytes: int,
        current_execution_bytes: int,
        current_total_bytes: int | None = None,
    ) -> None:
        """Enforce per-artifact, per-execution, and global storage quotas strictly."""
        if incoming_bytes > self.max_artifact_bytes():
            raise EvidenceQuotaExceededError(
                f"Artifact size {incoming_bytes} bytes exceeds single-artifact quota "
                f"({self.max_artifact_bytes()} bytes)."
            )
        if current_execution_bytes + incoming_bytes > self.max_execution_bytes():
            raise EvidenceQuotaExceededError(
                f"Execution evidence quota ({self.max_execution_bytes()} bytes) exceeded."
            )
        used_total = (
            current_total_bytes
            if current_total_bytes is not None
            else self.total_directory_bytes(self.evidence_root)
        )
        if used_total + incoming_bytes > self.max_total_storage_bytes():
            raise EvidenceQuotaExceededError(
                f"Global evidence storage quota ({self.max_total_storage_bytes()} bytes) exceeded."
            )

    def write_bytes_atomic(
        self,
        *,
        application_id: str,
        execution_id: str,
        subdir: str,
        filename: str,
        data: bytes,
        current_execution_bytes: int = 0,
    ) -> tuple[Path, str, int, str]:
        """Atomically persist bytes within execution directory after quota checks."""
        safe_sub = self.safe_segment(subdir, fallback="misc")
        safe_name = self.safe_segment(filename, fallback=f"{uuid.uuid4().hex}.bin")
        size_bytes = len(data)
        self.check_quotas(
            incoming_bytes=size_bytes,
            current_execution_bytes=current_execution_bytes,
        )
        base_dir = self.execution_dir(application_id=application_id, execution_id=execution_id) / safe_sub
        base_dir.mkdir(parents=True, exist_ok=True)
        dest = (base_dir / safe_name).resolve()
        if not dest.is_relative_to(base_dir.resolve()):
            raise ValidationError("Resolved artifact path escaped execution directory.")
        tmp = base_dir / f".tmp_{uuid.uuid4().hex}_{safe_name}"
        try:
            with tmp.open("wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, dest)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        rel = self.relative_to_root(dest)
        checksum = self.sha256_bytes(data)
        return dest, rel, size_bytes, checksum

    def adopt_existing_file(
        self,
        *,
        source_path: Path,
        application_id: str,
        execution_id: str,
        subdir: str,
        filename: str | None = None,
        move: bool = False,
        current_execution_bytes: int = 0,
    ) -> tuple[Path, str, int, str]:
        """Copy or move a Playwright-produced file into execution-scoped storage with quota check."""
        resolved_src = source_path.resolve()
        if not resolved_src.is_relative_to(self.storage_root):
            raise ValidationError("Source artifact escapes configured storage root.")
        if not resolved_src.is_file():
            raise NotFoundError("Source artifact file not found on disk.")

        size_bytes = resolved_src.stat().st_size
        self.check_quotas(
            incoming_bytes=size_bytes,
            current_execution_bytes=current_execution_bytes,
        )
        safe_sub = self.safe_segment(subdir, fallback="misc")
        safe_name = self.safe_segment(filename or resolved_src.name, fallback=f"{uuid.uuid4().hex}.dat")
        base_dir = self.execution_dir(application_id=application_id, execution_id=execution_id) / safe_sub
        base_dir.mkdir(parents=True, exist_ok=True)
        dest = (base_dir / safe_name).resolve()
        if not dest.is_relative_to(base_dir.resolve()):
            raise ValidationError("Resolved destination path escaped execution directory.")

        if resolved_src != dest:
            tmp = base_dir / f".tmp_{uuid.uuid4().hex}_{safe_name}"
            try:
                shutil.copy2(resolved_src, tmp)
                os.replace(tmp, dest)
                if move:
                    resolved_src.unlink(missing_ok=True)
            except Exception:
                tmp.unlink(missing_ok=True)
                raise

        checksum = self.sha256_file(dest)
        rel = self.relative_to_root(dest)
        return dest, rel, size_bytes, checksum

    def delete_relative_path(self, relative_path: str) -> int:
        """Delete an artifact inside storage_root safely and return reclaimed bytes."""
        try:
            target = self.resolve_safe_path(relative_path)
        except ValidationError:
            return 0
        if not target.is_file():
            return 0
        size = target.stat().st_size
        target.unlink(missing_ok=True)
        return size
