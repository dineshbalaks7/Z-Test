"""Bounded deterministic 2-way pairwise combination generator with exact pair coverage reporting."""

from itertools import combinations
from typing import Any

from app.schemas.test_data import PairwiseCoverageReport


class PairwiseGenerator:
    """Deterministic greedy IPOG-style pairwise combinator avoiding exhaustive Cartesian explosions."""

    @staticmethod
    def _is_excluded(
        combo: dict[str, Any],
        excluded_combinations: list[dict[str, Any]],
    ) -> bool:
        for rule in excluded_combinations:
            if rule and all(k in combo and combo[k] == v for k, v in rule.items()):
                return True
        return False

    def generate(
        self,
        *,
        factors: dict[str, list[Any]],
        required_combinations: list[dict[str, Any]] | None = None,
        excluded_combinations: list[dict[str, Any]] | None = None,
        max_combinations: int = 100,
    ) -> tuple[list[dict[str, Any]], PairwiseCoverageReport]:
        """Generate bounded 2-way combinations and compute actual covered vs uncovered pairs."""
        keys = [k for k, vals in factors.items() if vals]
        excluded = list(excluded_combinations or [])
        required = list(required_combinations or [])

        if len(keys) < 2:
            combos = [{k: v} for k in keys for v in factors[k]][:max_combinations]
            report = PairwiseCoverageReport(
                total_possible_pairs=0,
                covered_pairs=0,
                uncovered_pairs=0,
                excluded_incompatible_pairs=0,
                generated_combination_count=len(combos),
                complete_coverage_achieved=True,
                limit_applied=max_combinations,
                notes=["Fewer than two multi-valued factors present; no cross-field pairs required."],
            )
            return combos, report

        # Build universe of all 2-way pairs: (field_a, val_a, field_b, val_b)
        PairT = tuple[str, Any, str, Any]
        all_pairs: set[PairT] = set()
        excluded_pairs: set[PairT] = set()

        for f1, f2 in combinations(keys, 2):
            for v1 in factors[f1]:
                for v2 in factors[f2]:
                    p = (f1, v1, f2, v2)
                    all_pairs.add(p)
                    if self._is_excluded({f1: v1, f2: v2}, excluded):
                        excluded_pairs.add(p)

        target_pairs = all_pairs - excluded_pairs
        covered: set[PairT] = set()
        generated: list[dict[str, Any]] = []

        def _row_pairs(row: dict[str, Any]) -> set[PairT]:
            out: set[PairT] = set()
            for f1, f2 in combinations(keys, 2):
                if f1 in row and f2 in row:
                    out.add((f1, row[f1], f2, row[f2]))
            return out

        # 1. Seed required combinations first (validating each against all factors and exclusions)
        for req in required:
            if len(generated) >= max_combinations:
                break
            row = {k: (req[k] if k in req else factors[k][0]) for k in keys}
            if not self._is_excluded(row, excluded):
                generated.append(row)
                covered |= _row_pairs(row) & target_pairs

        # 2. Deterministically cover remaining target pairs using greedy pair maximization
        remaining = list(target_pairs - covered)
        remaining.sort(key=lambda p: (p[0], str(p[1]), p[2], str(p[3])))

        while remaining and len(generated) < max_combinations:
            seed_pair = remaining[0]
            f1, v1, f2, v2 = seed_pair
            candidate: dict[str, Any] = {f1: v1, f2: v2}

            for extra_k in keys:
                if extra_k in candidate:
                    continue
                best_val = factors[extra_k][0]
                best_gain = -1
                for val in factors[extra_k]:
                    trial = {**candidate, extra_k: val}
                    if self._is_excluded(trial, excluded):
                        continue
                    gain = sum(
                        1
                        for existing_k, existing_v in candidate.items()
                        for pair_key in (
                            (existing_k, existing_v, extra_k, val),
                            (extra_k, val, existing_k, existing_v),
                        )
                        if pair_key in target_pairs and pair_key not in covered
                    )
                    if gain > best_gain:
                        best_gain = gain
                        best_val = val
                candidate[extra_k] = best_val

            if self._is_excluded(candidate, excluded):
                # Cannot complete a valid full row for this pair due to exclusions; remove & advance
                remaining.pop(0)
                continue

            generated.append(candidate)
            covered |= _row_pairs(candidate) & target_pairs
            remaining = sorted(
                (target_pairs - covered),
                key=lambda p: (p[0], str(p[1]), p[2], str(p[3])),
            )

        uncovered_count = len(target_pairs - covered)
        notes: list[str] = []
        if uncovered_count > 0:
            notes.append(
                f"Reached max_combinations={max_combinations} with {uncovered_count} pair(s) still uncovered."
            )

        report = PairwiseCoverageReport(
            total_possible_pairs=len(all_pairs),
            covered_pairs=len(covered),
            uncovered_pairs=uncovered_count,
            excluded_incompatible_pairs=len(excluded_pairs),
            generated_combination_count=len(generated),
            complete_coverage_achieved=(uncovered_count == 0),
            limit_applied=max_combinations,
            notes=notes,
        )
        return generated, report
