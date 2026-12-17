"""Runtime test data reference validation and resolution for Module 5/6 execution."""

from typing import Any

from app.core.exceptions import ValidationError
from app.schemas.test_data import RuntimeDataRef
from app.test_data.unique_manager import UniqueDataManager


class RuntimeDataResolver:
    """
    Resolves dataset, static, credential vault, unique runtime ID, and captured workflow refs
    strictly at step execution time without persisting raw secrets to checkpoints or logs.
    """

    def __init__(
        self,
        *,
        dataset_values: dict[str, Any] | None = None,
        credential_vault: dict[str, str] | None = None,
        captured_outputs: dict[str, Any] | None = None,
        unique_manager: UniqueDataManager | None = None,
    ) -> None:
        self.dataset_values: dict[str, Any] = dict(dataset_values or {})
        self.credential_vault: dict[str, str] = dict(credential_vault or {})
        self.captured_outputs: dict[str, Any] = dict(captured_outputs or {})
        self.unique_manager = unique_manager

    @staticmethod
    def parse_ref(raw_ref: str) -> RuntimeDataRef | None:
        """Parse typed string refs (`dataset://`, `secret://`, `unique://`, `capture://`, `static://`)."""
        if not raw_ref or "://" not in raw_ref:
            return None
        scheme, key = raw_ref.split("://", 1)
        scheme = scheme.lower().strip()
        if scheme == "dataset":
            return RuntimeDataRef(source_type="dataset", key=key)
        if scheme == "secret":
            return RuntimeDataRef(source_type="credential_ref", key=key, is_sensitive=True)
        if scheme == "unique":
            return RuntimeDataRef(source_type="unique_runtime_id", key=key)
        if scheme == "capture":
            return RuntimeDataRef(source_type="captured_output", key=key)
        if scheme == "static":
            return RuntimeDataRef(source_type="static", key=key, default_value=key)
        return None

    def validate_step_references(self, steps: list[dict[str, Any]]) -> list[str]:
        """Return list of unresolved reference errors before executing a test case."""
        errors: list[str] = []
        for idx, step in enumerate(steps, start=1):
            raw_ref = step.get("test_data_ref")
            if not raw_ref or step.get("input_value") is not None:
                continue
            parsed = self.parse_ref(str(raw_ref))
            if parsed is None:
                continue
            if parsed.source_type == "dataset":
                if parsed.key not in self.dataset_values:
                    errors.append(
                        f"Step {idx}: dataset reference '{raw_ref}' missing from active dataset row."
                    )
                else:
                    nested = self.dataset_values[parsed.key]
                    if isinstance(nested, str) and nested.startswith("secret://"):
                        sk = nested.removeprefix("secret://")
                        if nested not in self.credential_vault and sk not in self.credential_vault:
                            errors.append(
                                f"Step {idx}: credential reference '{nested}' referenced by dataset missing from vault."
                            )
            elif parsed.source_type == "credential_ref":
                if raw_ref not in self.credential_vault and parsed.key not in self.credential_vault:
                    errors.append(
                        f"Step {idx}: secret reference '{raw_ref}' missing from credential vault."
                    )
            elif parsed.source_type == "captured_output":
                if parsed.key not in self.captured_outputs:
                    errors.append(
                        f"Step {idx}: captured workflow output '{raw_ref}' has not been captured."
                    )
        return errors

    def resolve_step_input(self, step: dict[str, Any]) -> tuple[Any, bool]:
        """
        Resolve input value for browser interaction.

        Returns (resolved_value, is_sensitive). Raw credentials never get logged or stored.
        """
        if step.get("input_value") is not None:
            raw = step["input_value"]
            if isinstance(raw, str):
                parsed = self.parse_ref(raw)
                if parsed is not None:
                    return self.resolve_ref(parsed)
            return raw, False

        raw_ref = step.get("test_data_ref")
        if raw_ref is None:
            return None, False

        ref_str = str(raw_ref)
        parsed = self.parse_ref(ref_str)
        if parsed is None:
            # Backward compatibility with Module 4 non-scheme synthetic keys like `boundary_el_...`
            if ref_str in self.dataset_values:
                val = self.dataset_values[ref_str]
                if isinstance(val, str) and val.startswith("secret://"):
                    return self.resolve_ref(RuntimeDataRef(source_type="credential_ref", key=val.removeprefix("secret://"), is_sensitive=True))
                return val, False
            return "test_synthetic_value", False

        return self.resolve_ref(parsed)

    def resolve_ref(self, ref: RuntimeDataRef) -> tuple[Any, bool]:
        """Resolve a parsed RuntimeDataRef strictly against approved sources."""
        if ref.source_type == "static":
            return ref.default_value if ref.default_value is not None else ref.key, ref.is_sensitive

        if ref.source_type == "credential_ref":
            full_key = f"secret://{ref.key}"
            if full_key in self.credential_vault:
                return self.credential_vault[full_key], True
            if ref.key in self.credential_vault:
                return self.credential_vault[ref.key], True
            if ref.default_value is not None:
                return ref.default_value, True
            raise ValidationError(f"Credential reference 'secret://{ref.key}' missing from vault.")

        if ref.source_type == "dataset":
            if ref.key not in self.dataset_values:
                if ref.default_value is not None:
                    return ref.default_value, ref.is_sensitive
                raise ValidationError(f"Dataset field '{ref.key}' missing from active dataset row.")
            val = self.dataset_values[ref.key]
            if isinstance(val, str) and val.startswith("secret://"):
                return self.resolve_ref(
                    RuntimeDataRef(
                        source_type="credential_ref",
                        key=val.removeprefix("secret://"),
                        is_sensitive=True,
                    )
                )
            return val, ref.is_sensitive

        if ref.source_type == "unique_runtime_id":
            if self.unique_manager is None:
                self.unique_manager = UniqueDataManager()
            val = self.unique_manager.generate_unique_id(key=ref.key)
            return val, False

        if ref.source_type == "captured_output":
            if ref.key not in self.captured_outputs:
                if ref.default_value is not None:
                    return ref.default_value, ref.is_sensitive
                raise ValidationError(f"Captured workflow output '{ref.key}' is not available.")
            return self.captured_outputs[ref.key], ref.is_sensitive

        raise ValidationError(f"Unsupported runtime data source_type '{ref.source_type}'.")
