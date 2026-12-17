"""Deterministic evidence filter preserving contradictory evidence and audit decisions."""

from typing import Any

from app.schemas.evidence import FilterDecision


class EvidenceFilter:
    """
    Filters noisy telemetry while guaranteeing failed, contradictory, and security events remain intact.
    """

    def filter_network_events(
        self,
        events: list[dict[str, Any]],
        *,
        exclude_background_polling: bool = True,
        endpoint_contains: str | None = None,
        contradictory_endpoints: set[str] | None = None,
    ) -> tuple[list[dict[str, Any]], FilterDecision]:
        """Filter network events while logging counts and preserving contradictory/error events."""
        included: list[dict[str, Any]] = []
        excluded = 0
        preserved_contradictory = 0
        contra = contradictory_endpoints or set()

        for ev in events:
            ep = str(ev.get("endpoint_path") or "")
            status_cat = str(ev.get("status_category") or "")
            is_err = status_cat in {"unexpected_http_error", "transport_failure", "incomplete"}
            is_contra = any(c in ep for c in contra)

            # Contradictory & unexpected errors are NEVER filtered out by polling/noise heuristics
            if is_err or is_contra:
                if is_contra:
                    preserved_contradictory += 1
                if endpoint_contains and endpoint_contains not in ep and not is_contra:
                    excluded += 1
                    continue
                included.append(ev)
                continue

            if exclude_background_polling and ev.get("is_background_polling"):
                excluded += 1
                continue
            if endpoint_contains and endpoint_contains not in ep:
                excluded += 1
                continue
            included.append(ev)

        decision = FilterDecision(
            filter_name="network_evidence_filter",
            included_count=len(included),
            excluded_count=excluded,
            preserved_contradictory_count=preserved_contradictory,
            reason=(
                "Excluded harmless polling/non-matching requests while strictly preserving "
                "unexpected HTTP errors, transport failures, incomplete requests, and contradictory evidence."
            ),
        )
        return included, decision

    @staticmethod
    def filter_timeline(
        events: list[dict[str, Any]],
        *,
        event_type: str | None = None,
        test_case_id: str | None = None,
        step_order: int | None = None,
        severity: str | None = None,
    ) -> tuple[list[dict[str, Any]], FilterDecision]:
        out: list[dict[str, Any]] = []
        for ev in events:
            if event_type and ev.get("event_type") != event_type:
                continue
            if test_case_id and ev.get("test_case_id") != test_case_id:
                continue
            if step_order is not None and ev.get("step_order") != step_order:
                continue
            if severity and ev.get("severity") != severity:
                continue
            out.append(ev)

        out.sort(key=lambda e: (str(e.get("timestamp_utc") or ""), int(e.get("sequence_id") or 0)))
        return out, FilterDecision(
            filter_name="timeline_filter",
            included_count=len(out),
            excluded_count=max(0, len(events) - len(out)),
            preserved_contradictory_count=0,
            reason="Filtered timeline chronologically by UTC timestamp and monotonic sequence_id.",
        )
