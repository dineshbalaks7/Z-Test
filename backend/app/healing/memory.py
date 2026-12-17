"""Persistent SQLite healing memory (no vector DB): promotes ONLY assertion-verified mappings."""

from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.healing.fingerprinter import ElementFingerprinter, locator_key
from app.healing.validator import HealingValidator
from app.models.healing import HealingAttempt, VerifiedHealingMapping
from app.repositories.healing_repository import HealingRepository
from app.schemas.browser import LocatorSpec
from app.schemas.healing import ElementFingerprint
from app.utils.datetime import utc_now

_MAX_FAILED_REUSES_BEFORE_INVALIDATION = 2


class HealingMemoryService:
    """Manages application-scoped verified healing mappings with live revalidation and invalidation."""

    def __init__(self, db: Session, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.repo = HealingRepository(db)
        self.validator = HealingValidator(settings)

    async def lookup_and_revalidate(
        self,
        *,
        browser_adapter: Any,
        browser_session_id: str,
        owner_id: str,
        application_id: str,
        original_locator: dict[str, Any],
        original_fingerprint: ElementFingerprint,
        action: str,
        current_page_url: str | None,
        page_fingerprint: str | None = None,
    ) -> tuple[VerifiedHealingMapping | None, LocatorSpec | None, list[str]]:
        """
        Find active application-scoped memory mappings and revalidate against live DOM.

        Invalidates stale mappings that repeatedly fail live DOM checks.
        """
        if not self.settings.HEALING_MEMORY_ENABLED:
            return None, None, []

        orig_key = locator_key(original_locator)
        path = ElementFingerprinter.extract_url_path(current_page_url or original_fingerprint.page_url)
        candidates = self.repo.find_active_mappings(
            owner_id=owner_id,
            application_id=application_id,
            original_locator_key=orig_key,
            page_url_path=path,
            page_fingerprint=page_fingerprint,
        )
        notes: list[str] = []
        for mapping in candidates:
            try:
                spec = LocatorSpec(**mapping.replacement_locator_json)
            except Exception:
                mapping.status = "invalidated"
                mapping.invalidation_reason = "Stored replacement locator failed schema parsing."
                self.db.flush()
                continue

            raw_fp = mapping.replacement_fingerprint_json
            cand_fp = (
                ElementFingerprint.model_validate(
                    {k: v for k, v in raw_fp.items() if k in ElementFingerprint.model_fields}
                )
                if raw_fp
                else None
            )
            val = await self.validator.validate_before_execution(
                browser_adapter=browser_adapter,
                browser_session_id=browser_session_id,
                owner_id=owner_id,
                proposed_locator=spec,
                original_fingerprint=original_fingerprint,
                candidate_fingerprint=cand_fp,
                action=action,
                current_page_url=current_page_url,
            )
            if val.valid:
                return mapping, spec, notes

            mapping.failed_reuse_count += 1
            notes.append(f"Memory mapping '{mapping.id}' failed live revalidation: {'; '.join(val.errors)}")
            if mapping.failed_reuse_count >= _MAX_FAILED_REUSES_BEFORE_INVALIDATION:
                mapping.status = "invalidated"
                mapping.invalidation_reason = (
                    f"Auto-invalidated after {mapping.failed_reuse_count} failed live revalidations."
                )
            self.db.flush()

        return None, None, notes

    def promote_verified_attempt(
        self,
        *,
        attempt: HealingAttempt,
        page_url: str | None,
        page_fingerprint: str | None = None,
        discovery_run_id: str | None = None,
        approval_reference: str | None = None,
    ) -> VerifiedHealingMapping | None:
        """Promote a verified healing attempt (where required assertions passed) into reusable memory."""
        if not self.settings.HEALING_MEMORY_ENABLED or not attempt.proposed_locator_json:
            return None

        url_path = ElementFingerprinter.extract_url_path(page_url)

        # If this attempt reused an existing mapping, record successful reuse cleanly
        if attempt.memory_mapping_id:
            existing = self.repo.get_mapping(attempt.memory_mapping_id)
            if existing is not None and existing.status == "active":
                existing.successful_reuse_count += 1
                existing.last_verified_at = utc_now()
                existing.verification_result = "verified"
                self.db.flush()
                return existing

        # Supersede matching active mapping if replacement differs, or update if identical
        actives = self.repo.find_active_mappings(
            owner_id=attempt.owner_id,
            application_id=attempt.application_id,
            original_locator_key=attempt.original_locator_key,
            page_url_path=url_path,
            page_fingerprint=page_fingerprint,
        )
        for act in actives:
            if act.replacement_locator_json == attempt.proposed_locator_json:
                act.successful_reuse_count += 1
                act.last_verified_at = utc_now()
                self.db.flush()
                return act
            act.status = "superseded"
            act.invalidation_reason = f"Superseded by newer verified healing attempt '{attempt.id}'."

        mapping = VerifiedHealingMapping(
            application_id=attempt.application_id,
            owner_id=attempt.owner_id,
            discovery_run_id=discovery_run_id,
            page_fingerprint=page_fingerprint,
            page_url_path=url_path,
            action_intent=attempt.action,
            original_locator_key=attempt.original_locator_key,
            original_locator_json=dict(attempt.original_locator_json or {}),
            replacement_locator_json=dict(attempt.proposed_locator_json or {}),
            original_fingerprint_json=dict(attempt.original_fingerprint_json or {}),
            replacement_fingerprint_json=dict(attempt.selected_fingerprint_json or {}),
            recovery_strategy=attempt.strategy_name,
            score_breakdown_json={
                "confidence_score": attempt.confidence_score,
                "score_margin": attempt.score_margin,
            },
            llm_recommendation_json=attempt.llm_recommendation_json,
            approval_reference=approval_reference,
            verification_result="verified",
            status="active",
            successful_reuse_count=0,
            failed_reuse_count=0,
            last_verified_at=utc_now(),
        )
        self.db.add(mapping)
        self.db.flush()
        return mapping

    def record_reuse_failure(self, mapping_id: str, reason: str) -> None:
        mapping = self.repo.get_mapping(mapping_id)
        if mapping is None:
            return
        mapping.failed_reuse_count += 1
        if mapping.failed_reuse_count >= _MAX_FAILED_REUSES_BEFORE_INVALIDATION:
            mapping.status = "invalidated"
            mapping.invalidation_reason = reason
        self.db.flush()
