"""Deterministic evidence correlator separating direct links from inferred temporal matches."""

from typing import Any


class EventCorrelator:
    """
    Correlates network/console/screenshot/healing events back to step & assertion boundaries.

    Invariant: never claims causal root cause solely from timestamps; marks temporal matches as
    `inferred_temporal` and leaves orphan background activity as `unassigned`.
    """

    def correlate_network_events_to_steps(
        self,
        *,
        network_events: list[dict[str, Any]],
        step_windows: list[dict[str, Any]],
        test_case_id: str,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """
        Assign network events using step sequence boundaries and build explicit correlation links.

        `step_windows` items carry `step_order`, `action`, `net_seq_start`, `net_seq_end`.
        """
        links: list[dict[str, Any]] = []
        enriched: list[dict[str, Any]] = []

        for ev in network_events:
            item = dict(ev)
            seq = int(item.get("sequence_id") or 0)
            req_id = str(item.get("request_id") or seq)
            matched_step: int | None = None
            corr_type = "unassigned"
            conf = "uncertain"
            reason = "No direct step boundary contained this sequence_id."

            for w in step_windows:
                s_start = int(w.get("net_seq_start") or 0)
                s_end = int(w.get("net_seq_end") or 0)
                if s_start < seq <= s_end:
                    matched_step = int(w["step_order"])
                    corr_type = "step_boundary"
                    conf = "deterministic"
                    reason = (
                        f"Network sequence_id {seq} fell strictly within step {matched_step} "
                        f"window ({s_start}, {s_end}]."
                    )
                    break

            if matched_step is None and step_windows:
                if item.get("is_background_polling"):
                    corr_type = "unassigned"
                    conf = "uncertain"
                    reason = "Periodic background polling request outside foreground step boundaries."
                else:
                    # Temporal delayed response fallback -> marked explicitly as inferred_temporal
                    last_step = int(step_windows[-1]["step_order"])
                    matched_step = last_step
                    corr_type = "inferred_temporal"
                    conf = "temporal_heuristic"
                    reason = (
                        f"Delayed network event arrived after step {last_step} action completion; "
                        "classified strictly as temporal heuristic, not proven causality."
                    )

            item["test_case_id"] = item.get("test_case_id") or test_case_id
            if item.get("step_order") is None:
                item["step_order"] = matched_step
            enriched.append(item)

            if matched_step is not None:
                links.append(
                    {
                        "source_kind": "test_step",
                        "source_id": f"{test_case_id}:step:{matched_step}",
                        "target_kind": "network_event",
                        "target_id": req_id,
                        "correlation_type": corr_type,
                        "confidence_label": conf,
                        "reason": reason,
                    }
                )
            else:
                links.append(
                    {
                        "source_kind": "test_case",
                        "source_id": test_case_id,
                        "target_kind": "network_event",
                        "target_id": req_id,
                        "correlation_type": "unassigned",
                        "confidence_label": "uncertain",
                        "reason": reason,
                    }
                )

            if item.get("redirect_from_url"):
                links.append(
                    {
                        "source_kind": "network_redirect_origin",
                        "source_id": str(item["redirect_from_url"])[:64],
                        "target_kind": "network_event",
                        "target_id": req_id,
                        "correlation_type": "redirect_chain",
                        "confidence_label": "deterministic",
                        "reason": "Playwright request.redirected_from chain link.",
                    }
                )

        return enriched, links

    def correlate_console_events_to_steps(
        self,
        *,
        console_events: list[dict[str, Any]],
        step_windows: list[dict[str, Any]],
        test_case_id: str,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        links: list[dict[str, Any]] = []
        enriched: list[dict[str, Any]] = []
        for idx, ev in enumerate(console_events):
            item = dict(ev)
            seq = int(item.get("sequence_id") or 0)
            matched_step: int | None = None
            corr_type = "unassigned"
            conf = "uncertain"
            reason = "Console message occurred outside explicit step execution boundaries."

            for w in step_windows:
                c_start = int(w.get("console_seq_start") or 0)
                c_end = int(w.get("console_seq_end") or 0)
                if c_start < seq <= c_end:
                    matched_step = int(w["step_order"])
                    corr_type = "step_boundary"
                    conf = "deterministic"
                    reason = f"Console sequence_id {seq} fell within step {matched_step} window ({c_start}, {c_end}]."
                    break

            item["test_case_id"] = item.get("test_case_id") or test_case_id
            if item.get("step_order") is None:
                item["step_order"] = matched_step
            enriched.append(item)

            links.append(
                {
                    "source_kind": "test_step" if matched_step is not None else "test_case",
                    "source_id": f"{test_case_id}:step:{matched_step}" if matched_step is not None else test_case_id,
                    "target_kind": "console_event",
                    "target_id": str(seq or idx),
                    "correlation_type": corr_type,
                    "confidence_label": conf,
                    "reason": reason,
                }
            )
        return enriched, links
