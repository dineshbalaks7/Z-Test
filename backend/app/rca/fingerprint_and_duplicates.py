"""Deterministic failure fingerprinting and RapidFuzz-assisted duplicate candidate detection."""

import hashlib
import json
import re
from urllib.parse import urlparse

from rapidfuzz import fuzz
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.rca import DefectDraft, FailureFingerprintRecord, PotentialDuplicateDefect
from app.schemas.rca import FailureCategory, FailureContextSchema

_UUID_RE = re.compile(r"\b[0-9a-f]{8,32}\b", re.I)
_NUM_SEGMENT_RE = re.compile(r"/\d+(?=/|$)")
_NUM_TOKEN_RE = re.compile(r"\b\d{4,}\b")


class FailureFingerprintGenerator:
    """
    Produces stable failure fingerprints ignoring volatile IDs and timestamps,
    while preserving distinct categories, endpoints, assertion types, and test intents.
    """

    @staticmethod
    def normalise_endpoint(raw_url_or_path: str | None) -> str | None:
        if not raw_url_or_path:
            return None
        path = urlparse(raw_url_or_path).path if "://" in raw_url_or_path else raw_url_or_path.split("?", 1)[0]
        path = _NUM_SEGMENT_RE.sub("/{id}", path or "/")
        path = _UUID_RE.sub("{uuid}", path)
        return path[:512]

    @staticmethod
    def normalise_signature(text: str | None) -> str:
        if not text:
            return ""
        s = _UUID_RE.sub("{uuid}", str(text).lower())
        s = _NUM_TOKEN_RE.sub("{num}", s)
        s = re.sub(r"\s+", " ", s).strip()
        return s[:512]

    def build_fingerprint(
        self,
        *,
        ctx: FailureContextSchema,
        categories: list[FailureCategory],
    ) -> dict[str, object]:
        primary_cat = str(categories[0] if categories else "unknown_failure")

        primary_net = next(
            (n for n in ctx.relevant_network_events if n.get("status_category") != "success"),
            None,
        )
        http_method = str(primary_net.get("method")).upper() if primary_net and primary_net.get("method") else None
        raw_ep = (
            primary_net.get("endpoint_path")
            if primary_net
            else (ctx.failed_assertions[0].get("expected_endpoint") if ctx.failed_assertions else None)
        )
        norm_ep = self.normalise_endpoint(str(raw_ep) if raw_ep else None)
        http_status = (
            int(primary_net["status_code"])
            if primary_net and isinstance(primary_net.get("status_code"), int)
            else None
        )

        assertion_type = (
            str(ctx.failed_assertions[0].get("assertion_type"))
            if ctx.failed_assertions
            else None
        )
        req_ref = ctx.approved_requirement_refs[0][:128] if ctx.approved_requirement_refs else None

        err_basis = (
            (primary_net.get("failure_reason") if primary_net else None)
            or (ctx.relevant_console_errors[0].get("message") if ctx.relevant_console_errors else None)
            or (ctx.failed_assertions[0].get("failure_reason") if ctx.failed_assertions else None)
            or ctx.actual_observed_result
        )
        norm_sig = self.normalise_signature(err_basis)
        intent = self.normalise_signature(ctx.test_case_title or ctx.original_test_objective)[:256]

        payload = {
            "application_id": ctx.application_id,
            "environment": ctx.environment,
            "application_version": ctx.application_version or "unspecified",
            "http_method": http_method,
            "normalised_endpoint": norm_ep,
            "http_status": http_status,
            "failure_category": primary_cat,
            "assertion_type": assertion_type,
            "requirement_ref": req_ref,
            "normalised_error_signature": norm_sig,
            "test_intent": intent,
        }
        fp_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()
        return {"fingerprint_hash": fp_hash, **payload}


class PotentialDuplicateDetector:
    """Identifies related defect drafts via deterministic signals + RapidFuzz without auto-merging."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.fp_gen = FailureFingerprintGenerator()

    def detect_candidates(
        self,
        db: Session,
        *,
        source_draft: DefectDraft,
        source_fp: dict[str, object],
        owner_id: str,
    ) -> list[PotentialDuplicateDefect]:
        if not self.settings.RCA_DUPLICATE_DETECTION_ENABLED:
            return []

        other_drafts = (
            db.query(DefectDraft)
            .filter(
                DefectDraft.application_id == source_draft.application_id,
                DefectDraft.owner_id == owner_id,
                DefectDraft.id != source_draft.id,
            )
            .order_by(DefectDraft.created_at.desc())
            .limit(100)
            .all()
        )
        if not other_drafts:
            return []

        src_cats = set(source_draft.failure_categories or [])
        src_ep = str(source_fp.get("normalised_endpoint") or "")
        src_sig = str(source_fp.get("normalised_error_signature") or "")
        src_actual = self.fp_gen.normalise_signature(source_draft.actual_behaviour)
        src_intent = self.fp_gen.normalise_signature(source_draft.affected_functionality)

        links: list[PotentialDuplicateDefect] = []
        for cand in other_drafts:
            cand_cats = set(cand.failure_categories or [])
            reasons: list[str] = []
            score = 0.0
            match_type: str | None = None

            if cand.failure_fingerprint == source_draft.failure_fingerprint:
                match_type = "exact_fingerprint"
                score = 1.0
                reasons.append("Exact deterministic failure fingerprint match.")
            else:
                # Never mark completely unrelated failure categories as duplicates just for matching HTTP code!
                if not (src_cats & cand_cats):
                    continue

                cand_sig = self.fp_gen.normalise_signature(cand.actual_behaviour)
                cand_intent = self.fp_gen.normalise_signature(cand.affected_functionality)
                sig_sim = fuzz.token_set_ratio(src_sig or src_actual, cand_sig) / 100.0 if (src_sig or src_actual) and cand_sig else 0.0
                intent_sim = fuzz.token_set_ratio(src_intent, cand_intent) / 100.0 if src_intent and cand_intent else 0.0

                same_ep = bool(src_ep and src_ep in (cand.actual_behaviour + " " + cand.description))
                if same_ep and sig_sim >= 0.72:
                    match_type = "endpoint_and_category"
                    score = round(0.5 * sig_sim + 0.3 * intent_sim + 0.2, 4)
                    reasons.append(f"Matching category {sorted(src_cats & cand_cats)} and normalised endpoint '{src_ep}'.")
                    reasons.append(f"Error signature similarity={sig_sim:.2f}.")
                elif sig_sim >= 0.85 and intent_sim >= 0.75:
                    match_type = "fuzzy_signature"
                    score = round(0.6 * sig_sim + 0.4 * intent_sim, 4)
                    reasons.append(
                        f"Compatible category {sorted(src_cats & cand_cats)}, signature similarity={sig_sim:.2f}, functionality similarity={intent_sim:.2f}."
                    )

            if match_type is not None and score >= 0.75:
                rec = PotentialDuplicateDefect(
                    source_defect_draft_id=source_draft.id,
                    candidate_defect_draft_id=cand.id,
                    owner_id=owner_id,
                    match_type=match_type,
                    similarity_score=min(1.0, score),
                    reasons_json=reasons,
                    status="potential_duplicate",
                )
                db.add(rec)
                links.append(rec)

        db.flush()
        return links
