"""Modular ExecutionEngine facade invoked by Module 5 LangGraph nodes."""

from app.core.config import Settings
from app.execution.assertion_engine import AssertionEngine, AssertionHandlerRegistry
from app.execution.classifier import ResultClassifier
from app.execution.cleanup import CleanupManager
from app.execution.evidence import EvidenceCaptureService
from app.execution.isolation import TestIsolationManager
from app.execution.metrics import ExecutionMetricsCalculator
from app.execution.preconditions import PreconditionValidator
from app.execution.step_executor import StepExecutor


class ExecutionEngine:
    """Reusable Module 6 test execution and assertion services wired to LangGraph."""

    def __init__(
        self,
        settings: Settings,
        *,
        assertion_registry: AssertionHandlerRegistry | None = None,
    ) -> None:
        self.settings = settings
        self.preconditions = PreconditionValidator(settings)
        self.step_executor = StepExecutor(settings)
        self.assertion_engine = AssertionEngine(settings, registry=assertion_registry)
        self.classifier = ResultClassifier()
        self.isolation = TestIsolationManager(settings)
        self.cleanup = CleanupManager(settings, self.step_executor)
        self.evidence = EvidenceCaptureService(settings)
        self.metrics = ExecutionMetricsCalculator()
