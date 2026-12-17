"""Deterministic canonical test case signature calculation and deduplication."""

import hashlib
import json

from app.schemas.planning import TestCaseSchema


def compute_test_signature(case: TestCaseSchema) -> str:
    """Compute a deterministic canonical signature preserving distinct boundaries and requirements."""
    step_tuples = [
        (
            s.action,
            s.target_page_id or "",
            s.target_element_id or "",
            s.locator.strategy if s.locator else "",
            s.locator.value or "" if s.locator else "",
            s.locator.role or "" if s.locator else "",
            s.locator.name or "" if s.locator else "",
            s.input_value if s.input_value is not None else (s.test_data_ref or ""),
            s.url or "",
            s.key or "",
            s.attribute or "",
        )
        for s in sorted(case.steps, key=lambda x: x.step_order)
    ]
    assertion_tuples = [
        (
            a.assertion_type,
            a.target_element_id or "",
            str(a.expected_value) if a.expected_value is not None else "",
            a.match_mode,
        )
        for a in case.assertions
    ]
    payload = {
        "page_ids": sorted(set(case.page_ids)),
        "requirement_ids": sorted(set(case.requirement_ids)),
        "steps": step_tuples,
        "assertions": assertion_tuples,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class TestCaseDeduplicator:
    """Removes exact canonical duplicates while keeping distinct boundary and requirement scenarios."""

    def deduplicate(self, cases: list[TestCaseSchema]) -> tuple[list[TestCaseSchema], int]:
        """Assign canonical signatures and return (unique_cases, duplicates_removed_count)."""
        seen: set[str] = set()
        unique: list[TestCaseSchema] = []
        removed = 0

        for case in cases:
            sig = compute_test_signature(case)
            updated = case.model_copy(update={"signature": sig})
            if sig in seen:
                removed += 1
                continue
            seen.add(sig)
            unique.append(updated)

        return unique, removed
