"""Unique test identifier generation and resource tracking without modifying existing records."""

import uuid


class UniqueDataManager:
    """
    Generates collision-resistant identifiers scoped to an execution and dataset.

    Note: Scoped unique identifiers prevent collisions across test runs using deterministic counters
    and UUID entropy, but cannot prove global application-wide uniqueness without querying an
    authorised application interface.
    """

    def __init__(self, *, prefix: str = "ZTEST", execution_id: str = "local", dataset_id: str = "ds") -> None:
        self.prefix = prefix.strip() or "ZTEST"
        self.execution_id = execution_id
        self.dataset_id = dataset_id
        self._counters: dict[str, int] = {}
        self.generated_identifiers: list[dict[str, str]] = []

    def generate_unique_id(
        self,
        *,
        key: str = "id",
        pattern: str = "{prefix}_{exec}_{ds}_{counter}_{rand}",
        deterministic_only: bool = False,
    ) -> str:
        """Generate a tracked unique identifier scoped to this execution and dataset."""
        cnt = self._counters.get(key, 0) + 1
        self._counters[key] = cnt
        rand_part = "000000" if deterministic_only else uuid.uuid4().hex[:6]
        val = pattern.format(
            prefix=self.prefix,
            key=key,
            exec=self.execution_id[:8],
            ds=self.dataset_id[:8],
            counter=f"{cnt:04d}",
            rand=rand_part,
        )
        self.generated_identifiers.append({"key": key, "value": val})
        return val

    def tracked_values(self) -> list[str]:
        """Return unique identifier values generated during this execution scope."""
        return [item["value"] for item in self.generated_identifiers]
