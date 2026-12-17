"""Deterministic plan cache key calculation considering app, discovery, model, prompt, schema, and safety."""

import hashlib
import json

from app.core.config import Settings
from app.planning.prompts import PROMPT_VERSION, SAFETY_POLICY_VERSION, SCHEMA_VERSION
from app.schemas.discovery import ApplicationMapSchema
from app.schemas.planning import StartPlanningRequest


class PlanCacheKeyBuilder:
    """Computes version-aware cache keys for test plan reuse within the same app and owner."""

    @staticmethod
    def build(
        *,
        app_map: ApplicationMapSchema,
        request: StartPlanningRequest,
        settings: Settings,
    ) -> str:
        """Build a SHA-256 cache key incorporating all invalidation dimensions."""
        fingerprints = sorted(
            (p.normalised_url, p.fingerprint) for p in app_map.page_fingerprints
        )
        normalised_reqs = " ".join(request.requirements_text.strip().split()).lower()
        payload = {
            "application_id": app_map.application_id,
            "owner_id": request.owner_id,
            "fingerprints": fingerprints,
            "requirements": normalised_reqs,
            "target_page_ids": sorted(request.target_page_ids),
            "target_form_ids": sorted(request.target_form_ids),
            "target_workflow_ids": sorted(request.target_workflow_ids),
            "approved_locators": [
                loc.model_dump(exclude_none=True) for loc in request.approved_user_locators
            ],
            "model": settings.GROQ_MODEL,
            "use_llm": settings.PLANNING_LLM_ENABLED and request.use_llm is not False,
            "temperature": settings.LLM_TEMPERATURE,
            "prompt_version": PROMPT_VERSION,
            "schema_version": SCHEMA_VERSION,
            "safety_policy_version": SAFETY_POLICY_VERSION,
        }
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()
