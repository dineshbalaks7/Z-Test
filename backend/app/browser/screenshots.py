"""Secure screenshot capture, sensitive-element masking, and bounded evidence storage service."""

from pathlib import Path
from typing import Literal
import uuid

from playwright.async_api import Locator

from app.browser.locators import LocatorResolver
from app.browser.session import BrowserSession
from app.core.config import Settings
from app.core.exceptions import EvidenceQuotaExceededError, NotFoundError, ValidationError
from app.core.security import sanitise_url
from app.core.storage import ensure_storage_directories
from app.schemas.browser import LocatorSpec, ScreenshotMetadata, ScreenshotType
from app.utils.datetime import utc_now

_DEFAULT_SENSITIVE_MASK_SELECTORS: tuple[str, ...] = (
    "input[type='password']",
    "[data-sensitive='true']",
    "[autocomplete='current-password']",
    "[autocomplete='new-password']",
)


class ScreenshotService:
    """Captures viewport, full-page, and element screenshots safely inside configured storage."""

    def __init__(self, settings: Settings, locator_resolver: LocatorResolver) -> None:
        self.settings = settings
        self.locator_resolver = locator_resolver

    def _screenshots_dir(self) -> Path:
        paths = ensure_storage_directories(self.settings)
        return paths.screenshots.resolve()

    def _safe_target_path(self, filename: str, *, base_dir: Path | None = None) -> Path:
        if Path(filename).name != filename or ".." in filename or "/" in filename or "\\" in filename:
            raise ValidationError("Invalid screenshot filename.")
        resolved_base = (base_dir or self._screenshots_dir()).resolve()
        resolved_base.mkdir(parents=True, exist_ok=True)
        target = (resolved_base / filename).resolve()
        if not target.is_relative_to(resolved_base):
            raise ValidationError("Screenshot path escapes configured storage directory.")
        return target

    async def _resolve_mask_locators(
        self,
        session: BrowserSession,
        *,
        mask_sensitive: bool,
        extra_selectors: list[str] | None,
    ) -> list[Locator]:
        if not mask_sensitive and not extra_selectors:
            return []
        selectors: list[str] = []
        if mask_sensitive:
            selectors.extend(_DEFAULT_SENSITIVE_MASK_SELECTORS)
        for sel in extra_selectors or []:
            if sel and sel not in selectors:
                selectors.append(sel)

        masks: list[Locator] = []
        for sel in selectors:
            try:
                loc = session.page.locator(sel)
                cnt = await loc.count()
                if cnt > 0:
                    masks.append(loc)
            except Exception:
                continue
        return masks

    async def capture(
        self,
        session: BrowserSession,
        *,
        screenshot_type: ScreenshotType = "viewport",
        locator_spec: LocatorSpec | None = None,
        timeout_ms: int | None = None,
        image_format: Literal["png", "jpeg"] | None = None,
        mask_sensitive: bool | None = None,
        mask_selectors: list[str] | None = None,
        target_dir: Path | None = None,
        max_bytes: int | None = None,
    ) -> ScreenshotMetadata:
        """Capture a screenshot with optional sensitive masking and size enforcement."""
        fmt: Literal["png", "jpeg"] = image_format or self.settings.EVIDENCE_SCREENSHOT_FORMAT
        ext = "jpg" if fmt == "jpeg" else "png"
        mime_type = "image/jpeg" if fmt == "jpeg" else "image/png"
        should_mask = (
            self.settings.EVIDENCE_SCREENSHOT_MASK_SENSITIVE
            if mask_sensitive is None
            else bool(mask_sensitive)
        )
        size_cap = (
            max_bytes
            if max_bytes is not None
            else int(self.settings.EVIDENCE_MAX_ARTIFACT_MB * 1024 * 1024)
        )

        screenshot_id = uuid.uuid4().hex
        filename = f"{session.session_id}_{screenshot_id}.{ext}"
        target_path = self._safe_target_path(filename, base_dir=target_dir)
        effective_timeout = timeout_ms or self.settings.BROWSER_ACTION_TIMEOUT_MS
        masks = await self._resolve_mask_locators(
            session,
            mask_sensitive=should_mask,
            extra_selectors=mask_selectors,
        )

        shot_kwargs: dict[str, object] = {
            "path": str(target_path),
            "type": fmt,
            "timeout": effective_timeout,
        }
        if fmt == "jpeg":
            shot_kwargs["quality"] = 85
        if masks:
            shot_kwargs["mask"] = masks

        try:
            if screenshot_type == "element":
                if locator_spec is None:
                    raise ValidationError("locator is required when screenshot_type='element'.")
                resolved = await self.locator_resolver.resolve(session, locator_spec)
                if resolved.element_handle is not None:
                    # ElementHandle.screenshot does not accept mask kwarg
                    elem_kwargs = {k: v for k, v in shot_kwargs.items() if k != "mask"}
                    await resolved.element_handle.screenshot(**elem_kwargs)  # type: ignore[arg-type]
                elif resolved.locator is not None:
                    await resolved.locator.screenshot(**shot_kwargs)  # type: ignore[arg-type]
            elif screenshot_type == "full_page":
                await session.page.screenshot(full_page=True, **shot_kwargs)  # type: ignore[arg-type]
            else:
                await session.page.screenshot(full_page=False, **shot_kwargs)  # type: ignore[arg-type]
        except Exception:
            if target_path.exists():
                target_path.unlink(missing_ok=True)
            raise

        size_bytes = target_path.stat().st_size
        if size_cap > 0 and size_bytes > size_cap:
            target_path.unlink(missing_ok=True)
            raise EvidenceQuotaExceededError(
                f"Captured screenshot size ({size_bytes} bytes) exceeds configured cap ({size_cap} bytes)."
            )

        metadata = ScreenshotMetadata(
            screenshot_id=screenshot_id,
            session_id=session.session_id,
            filename=filename,
            screenshot_type=screenshot_type,
            page_url=sanitise_url(session.page.url),
            timestamp=utc_now(),
            size_bytes=size_bytes,
            mime_type=mime_type,
            masked=bool(masks),
        )
        session.screenshots[screenshot_id] = metadata
        session.screenshot_paths[screenshot_id] = target_path
        session.touch()
        return metadata

    def resolve_session_screenshot(
        self, session: BrowserSession, screenshot_id: str
    ) -> tuple[Path, ScreenshotMetadata]:
        """Return verified disk path and metadata for a screenshot belonging to the session."""
        metadata = session.screenshots.get(screenshot_id)
        if metadata is None:
            raise NotFoundError(
                f"Screenshot '{screenshot_id}' was not found for session '{session.session_id}'."
            )
        explicit_path = session.screenshot_paths.get(screenshot_id)
        if explicit_path is not None:
            path = explicit_path.resolve()
            if not path.is_relative_to(self.settings.storage_root.resolve()):
                raise ValidationError("Screenshot path escapes configured storage directory.")
        else:
            path = self._safe_target_path(metadata.filename)
        if not path.is_file():
            raise NotFoundError(f"Screenshot artifact '{metadata.filename}' is missing on disk.")
        return path, metadata
