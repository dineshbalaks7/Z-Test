"""Deterministic candidate ranking, score-margin tie detection, and decision thresholding."""

from dataclasses import dataclass

from app.core.config import Settings
from app.schemas.healing import HealingCandidate, HealingDecisionCategory


@dataclass(frozen=True, slots=True)
class RankedDecision:
    """Structured ranking outcome enforcing minimum score & separation guarantees."""

    decision_category: HealingDecisionCategory
    selected_candidate: HealingCandidate | None
    ranked_candidates: list[HealingCandidate]
    top_score: float
    second_score: float | None
    score_margin: float | None
    ambiguous_tie: bool
    reason: str


class CandidateRanker:
    """Ranks scored candidates deterministically without selecting ambiguous close ties automatically."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def rank_and_evaluate(
        self,
        candidates: list[HealingCandidate],
        *,
        llm_enabled: bool,
    ) -> RankedDecision:
        """Sort candidates, check score margin, and assign conservative decision category."""
        if not candidates:
            return RankedDecision(
                decision_category="candidate_rejected",
                selected_candidate=None,
                ranked_candidates=[],
                top_score=0.0,
                second_score=None,
                score_margin=None,
                ambiguous_tie=False,
                reason="No replacement candidates observed on current page.",
            )

        sorted_cands = sorted(
            candidates,
            key=lambda c: (
                1 if c.score_breakdown.hard_gate_passed else 0,
                1 if c.unique_on_page else 0,
                c.score_breakdown.weighted_score,
            ),
            reverse=True,
        )

        re_ranked: list[HealingCandidate] = []
        for idx, c in enumerate(sorted_cands, start=1):
            re_ranked.append(c.model_copy(update={"rank": idx}))

        eligible = [
            c
            for c in re_ranked
            if c.score_breakdown.hard_gate_passed and c.unique_on_page and c.is_compatible
        ]
        if not eligible:
            return RankedDecision(
                decision_category="candidate_rejected",
                selected_candidate=None,
                ranked_candidates=re_ranked,
                top_score=re_ranked[0].score_breakdown.weighted_score,
                second_score=re_ranked[1].score_breakdown.weighted_score if len(re_ranked) > 1 else None,
                score_margin=None,
                ambiguous_tie=False,
                reason=re_ranked[0].score_breakdown.hard_gate_failures[0]
                if re_ranked[0].score_breakdown.hard_gate_failures
                else "No candidate satisfied hard compatibility and uniqueness gates.",
            )

        top = eligible[0]
        top_score = top.score_breakdown.weighted_score
        second_score = eligible[1].score_breakdown.weighted_score if len(eligible) > 1 else None
        margin = round(top_score - second_score, 4) if second_score is not None else None
        ambiguous = bool(margin is not None and margin < self.settings.HEALING_MIN_SCORE_MARGIN)

        auto_th = self.settings.HEALING_AUTO_THRESHOLD
        llm_th = self.settings.HEALING_LLM_THRESHOLD
        rev_th = self.settings.HEALING_REVIEW_THRESHOLD

        if top_score < rev_th:
            return RankedDecision(
                decision_category="candidate_rejected",
                selected_candidate=None,
                ranked_candidates=re_ranked,
                top_score=top_score,
                second_score=second_score,
                score_margin=margin,
                ambiguous_tie=ambiguous,
                reason=(
                    f"Top candidate score ({top_score:.3f}) below review threshold ({rev_th:.2f}); refusing substitution."
                ),
            )

        if ambiguous:
            if llm_enabled and top_score >= rev_th:
                return RankedDecision(
                    decision_category="llm_recommendation_required",
                    selected_candidate=None,
                    ranked_candidates=re_ranked,
                    top_score=top_score,
                    second_score=second_score,
                    score_margin=margin,
                    ambiguous_tie=True,
                    reason=(
                        f"Ambiguous candidates (margin={margin:.3f} < {self.settings.HEALING_MIN_SCORE_MARGIN:.2f}); "
                        "cannot select deterministically without disambiguation."
                    ),
                )
            return RankedDecision(
                decision_category="human_review_required",
                selected_candidate=top,
                ranked_candidates=re_ranked,
                top_score=top_score,
                second_score=second_score,
                score_margin=margin,
                ambiguous_tie=True,
                reason=(
                    f"Ambiguous tie between top candidates (margin={margin:.3f} < {self.settings.HEALING_MIN_SCORE_MARGIN:.2f}); human review required."
                ),
            )

        if top_score >= auto_th:
            return RankedDecision(
                decision_category="auto_eligible",
                selected_candidate=top,
                ranked_candidates=re_ranked,
                top_score=top_score,
                second_score=second_score,
                score_margin=margin,
                ambiguous_tie=False,
                reason=f"Candidate '{top.candidate_id}' cleared automatic threshold ({top_score:.3f} >= {auto_th:.2f}).",
            )

        if top_score >= llm_th:
            if llm_enabled:
                return RankedDecision(
                    decision_category="llm_recommendation_required",
                    selected_candidate=None,
                    ranked_candidates=re_ranked,
                    top_score=top_score,
                    second_score=second_score,
                    score_margin=margin,
                    ambiguous_tie=False,
                    reason=f"Score ({top_score:.3f}) falls in LLM disambiguation band [{llm_th:.2f}, {auto_th:.2f}).",
                )
            return RankedDecision(
                decision_category="additional_validation_required",
                selected_candidate=top,
                ranked_candidates=re_ranked,
                top_score=top_score,
                second_score=second_score,
                score_margin=margin,
                ambiguous_tie=False,
                reason=(
                    f"Score ({top_score:.3f}) in intermediate band with LLM disabled; additional validation/review applied."
                ),
            )

        return RankedDecision(
            decision_category="human_review_required",
            selected_candidate=top,
            ranked_candidates=re_ranked,
            top_score=top_score,
            second_score=second_score,
            score_margin=margin,
            ambiguous_tie=False,
            reason=f"Score ({top_score:.3f}) requires human review before substitution.",
        )
