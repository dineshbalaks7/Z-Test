"""Natural language requirement parsing, ambiguity detection, and LLM-assisted analysis."""

import json
import re

from app.llm.service import LLMCallBudget, LLMService
from app.planning.context_builder import PreparedPlanningContext
from app.planning.llm_schemas import LLMRequirementAnalysisOutput
from app.planning.prompts import REQUIREMENT_ANALYSIS_SYSTEM_PROMPT
from app.schemas.planning import RequirementReferenceSchema

_SPLIT_RE = re.compile(r"(?:\r?\n)+\s*(?:[-*]|\d+[.)])?\s*")
_NEGATIVE_RE = re.compile(r"\b(invalid|negative|error|fail|missing|empty|reject|wrong|boundary|min|max)\b", re.IGNORECASE)
_NAV_RE = re.compile(r"\b(navigat|menu|link|sidebar|route|breadcrumb|pagination|redirect)\b", re.IGNORECASE)
_REGRESSION_RE = re.compile(r"\b(regression|existing|smoke|baseline)\b", re.IGNORECASE)
_BOUNDARY_RE = re.compile(r"\b(boundary|min(?:imum)?|max(?:imum)?|length|limit|range)\b", re.IGNORECASE)
_VAGUE_RE = re.compile(r"\b(works?\s+properly|everything\s+works|test\s+all|verify\s+correctly|handle\s+errors?)\b", re.IGNORECASE)
_EXPECTED_CUE_RE = re.compile(r"\b(should|must|expect|verify|display|show|redirect|return|prevent|block|allow)\b", re.IGNORECASE)


class RequirementAnalyzer:
    """Decomposes natural language testing requirements and flags missing or ambiguous expectations."""

    def __init__(self, llm_service: LLMService) -> None:
        self.llm_service = llm_service

    async def analyze(
        self,
        *,
        requirements_text: str,
        context: PreparedPlanningContext,
        budget: LLMCallBudget,
    ) -> list[RequirementReferenceSchema]:
        """Parse user requirements and enrich with LLM interpretation within call budget."""
        base_refs = self.analyze_without_llm(requirements_text)

        # Use LLM for requirement interpretation when budget allows
        if budget.calls_made < budget.max_calls:
            payload = {
                "requirements": [{"req_id": r.req_id, "text": r.raw_text} for r in base_refs],
            }
            user_prompt = (
                "Analyze these user requirements against the discovered application context.\n"
                f"<user_requirements>\n{json.dumps(payload, ensure_ascii=False)}\n</user_requirements>\n"
                f"<untrusted_website_context>\n{context.compact_json}\n</untrusted_website_context>"
            )
            response = await self.llm_service.generate_structured(
                system_prompt=REQUIREMENT_ANALYSIS_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                schema=LLMRequirementAnalysisOutput,
                purpose="requirement_analysis",
                budget=budget,
            )
            by_id = {item.req_id: item for item in response.parsed.requirements}
            merged: list[RequirementReferenceSchema] = []
            for base in base_refs:
                ai_item = by_id.get(base.req_id)
                if ai_item is None:
                    merged.append(base)
                    continue
                merged.append(
                    RequirementReferenceSchema(
                        req_id=base.req_id,
                        raw_text=base.raw_text,
                        category=ai_item.category,
                        target_scope=ai_item.target_scope,
                        explicit_expectations=list(
                            dict.fromkeys(ai_item.explicit_expectations or base.explicit_expectations)
                        ),
                        inferred_assumptions=list(
                            dict.fromkeys(ai_item.inferred_assumptions + base.inferred_assumptions)
                        ),
                        missing_expectations=list(
                            dict.fromkeys(ai_item.missing_expectations + base.missing_expectations)
                        ),
                        ambiguities=list(dict.fromkeys(ai_item.ambiguities + base.ambiguities)),
                        needs_clarification=bool(
                            ai_item.needs_clarification or base.needs_clarification
                        ),
                    )
                )
            return merged

        return base_refs

    @classmethod
    def analyze_without_llm(cls, requirements_text: str) -> list[RequirementReferenceSchema]:
        """Preserve explicit requirements and uncertainty when a provider is unavailable."""
        return [cls._heuristic_analyze(idx + 1, clause)
                for idx, clause in enumerate(cls._split_requirements(requirements_text))]

    @staticmethod
    def _split_requirements(text: str) -> list[str]:
        parts = [p.strip() for p in _SPLIT_RE.split(text.strip()) if p.strip()]
        if not parts:
            return [text.strip()]
        return parts[:25]

    @staticmethod
    def _heuristic_analyze(index: int, clause: str) -> RequirementReferenceSchema:
        req_id = f"REQ-{index}"
        if _BOUNDARY_RE.search(clause):
            category = "boundary"
        elif _NEGATIVE_RE.search(clause):
            category = "negative"
        elif _NAV_RE.search(clause):
            category = "navigation"
        elif _REGRESSION_RE.search(clause):
            category = "regression"
        else:
            category = "functional"

        explicit: list[str] = []
        inferred: list[str] = []
        missing: list[str] = []
        ambiguities: list[str] = []

        if _EXPECTED_CUE_RE.search(clause):
            explicit.append(clause)
        else:
            missing.append("No explicit expected outcome stated in requirement.")
            inferred.append("Expected outcome must be confirmed before execution.")

        if _VAGUE_RE.search(clause):
            ambiguities.append("Requirement uses broad/underspecified phrasing without concrete acceptance criteria.")

        needs_clarification = bool(missing or ambiguities)

        return RequirementReferenceSchema(
            req_id=req_id,
            raw_text=clause,
            category=category,
            target_scope="regression" if category == "regression" else "workflow",
            explicit_expectations=explicit,
            inferred_assumptions=inferred,
            missing_expectations=missing,
            ambiguities=ambiguities,
            needs_clarification=needs_clarification,
        )
