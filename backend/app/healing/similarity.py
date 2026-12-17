"""Deterministic RapidFuzz multi-feature element similarity engine with transparent score breakdown."""

from dataclasses import dataclass, field

from rapidfuzz import fuzz

from app.healing.candidate_generator import has_conflicting_intent
from app.schemas.healing import ElementFingerprint, SimilarityScoreBreakdown

DEFAULT_FEATURE_WEIGHTS: dict[str, float] = {
    "accessible_name": 0.25,
    "visible_text": 0.20,
    "label": 0.15,
    "role_compatibility": 0.12,
    "input_type_compatibility": 0.08,
    "form_context": 0.08,
    "nearby_heading": 0.06,
    "stable_attributes": 0.06,
}

_ROLE_COMPATIBLE_GROUPS: list[set[str]] = [
    {"button", "submit"},
    {"textbox", "input", "textarea", "searchbox"},
    {"combobox", "select", "listbox"},
    {"checkbox", "switch", "radio"},
    {"link", "a"},
]


def _str_sim(a: str | None, b: str | None) -> float | None:
    """Return RapidFuzz normalized similarity (0..1) or None when original feature is absent."""
    if not a:
        return None
    if not b:
        return 0.0
    na = a.strip().lower()
    nb = b.strip().lower()
    if na == nb:
        return 1.0
    score = max(fuzz.token_sort_ratio(na, nb), fuzz.WRatio(na, nb)) / 100.0
    return round(min(1.0, max(0.0, score)), 4)


def _roles_compatible(r1: str | None, r2: str | None) -> float | None:
    if not r1:
        return None
    if not r2:
        return 0.0
    lr1, lr2 = r1.strip().lower(), r2.strip().lower()
    if lr1 == lr2:
        return 1.0
    for grp in _ROLE_COMPATIBLE_GROUPS:
        if lr1 in grp and lr2 in grp:
            return 0.85
    return 0.0


@dataclass(slots=True)
class SimilarityEngine:
    """Calculates deterministic heuristic similarity while keeping hard safety gates separate."""

    weights: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_FEATURE_WEIGHTS))

    def score_candidate(
        self,
        *,
        original: ElementFingerprint,
        candidate: ElementFingerprint,
        cand_unique: bool = True,
        cand_rejections: list[str] | None = None,
    ) -> SimilarityScoreBreakdown:
        """Compute hard compatibility status and per-feature weighted score without inflating missing fields."""
        hard_failures: list[str] = list(cand_rejections or [])
        if not cand_unique:
            msg = "Candidate does not resolve uniquely on current page."
            if msg not in hard_failures:
                hard_failures.append(msg)

        if original.is_sensitive != candidate.is_sensitive:
            hard_failures.append("Sensitive/password barrier mismatch.")

        conflict = has_conflicting_intent(original, candidate)
        if conflict and conflict not in hard_failures:
            hard_failures.append(conflict)

        # Feature similarities (None = feature absent on original, explicitly recorded in missing_features)
        acc_name_s = _str_sim(original.accessible_name, candidate.accessible_name)
        vis_text_s = _str_sim(original.visible_text, candidate.visible_text)
        label_s = _str_sim(original.associated_label or original.placeholder, candidate.associated_label or candidate.placeholder)
        role_s = _roles_compatible(
            original.semantic_role or original.html_tag,
            candidate.semantic_role or candidate.html_tag,
        )
        itype_s: float | None = None
        if original.input_type:
            if candidate.input_type:
                itype_s = 1.0 if original.input_type.lower() == candidate.input_type.lower() else (
                    0.5 if {original.input_type.lower(), candidate.input_type.lower()}.issubset({"text", "email", "search", "tel", "url"}) else 0.0
                )
            else:
                itype_s = 0.0

        form_s = _str_sim(original.form_context, candidate.form_context)

        heading_s: float | None = None
        if original.nearby_headings:
            if not candidate.nearby_headings:
                heading_s = 0.0
            else:
                best_h = max(
                    _str_sim(h1, h2) or 0.0
                    for h1 in original.nearby_headings
                    for h2 in candidate.nearby_headings
                )
                heading_s = round(best_h, 4)

        attr_s: float | None = None
        orig_attrs = {
            k: v
            for k, v in (original.stable_attributes or {}).items()
            if k not in {"type", "role"}
        }
        if orig_attrs:
            cand_attrs = candidate.stable_attributes or {}
            sims: list[float] = []
            for k, v in orig_attrs.items():
                sims.append(_str_sim(v, cand_attrs.get(k)) or 0.0)
            attr_s = round(sum(sims) / len(sims), 4) if sims else 0.0

        feature_map: dict[str, float | None] = {
            "accessible_name": acc_name_s,
            "visible_text": vis_text_s,
            "label": label_s,
            "role_compatibility": role_s,
            "input_type_compatibility": itype_s,
            "form_context": form_s,
            "nearby_heading": heading_s,
            "stable_attributes": attr_s,
        }

        missing: list[str] = []
        active_weights: dict[str, float] = {}
        weighted_sum = 0.0
        total_active_weight = 0.0

        for fname, val in feature_map.items():
            w = float(self.weights.get(fname, 0.0))
            if val is None:
                missing.append(fname)
            else:
                active_weights[fname] = w
                weighted_sum += val * w
                total_active_weight += w

        if total_active_weight <= 0.0:
            raw_weighted = 0.0
        else:
            raw_weighted = weighted_sum / total_active_weight
            # Anti-inflation coverage guard: when fewer than 35% of configured evidence weight is present
            # on the original fingerprint, scale down so scarce metadata cannot trigger automatic recovery.
            if total_active_weight < 0.35:
                raw_weighted *= (total_active_weight / 0.35)

        if hard_failures:
            # Cap failing hard-gate candidates strictly below review threshold
            raw_weighted = min(raw_weighted, 0.25)

        return SimilarityScoreBreakdown(
            accessible_name_score=acc_name_s,
            visible_text_score=vis_text_s,
            label_score=label_s,
            role_compatibility_score=role_s,
            input_type_compatibility_score=itype_s,
            form_context_score=form_s,
            nearby_heading_score=heading_s,
            stable_attribute_score=attr_s,
            weighted_score=round(min(1.0, max(0.0, raw_weighted)), 4),
            active_feature_weights=active_weights,
            missing_features=missing,
            hard_gate_passed=(len(hard_failures) == 0),
            hard_gate_failures=hard_failures,
        )
