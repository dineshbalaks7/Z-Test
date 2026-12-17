"""Application configuration loaded from environment variables via Pydantic Settings."""

from functools import lru_cache
import json
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    """Centralised runtime settings for Z-Test."""

    model_config = SettingsConfigDict(
        env_file=(
            str(PROJECT_ROOT_DIR / ".env"),
            str(BACKEND_DIR / ".env"),
            ".env",
        ),
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # Application
    HEALTH_SCORE_ENABLED: bool = True
    HEALTH_SCORE_HEALTHY_THRESHOLD: float = Field(default=90, ge=0, le=100)
    HEALTH_SCORE_IMPROVEMENT_THRESHOLD: float = Field(default=75, ge=0, le=100)
    HEALTH_SCORE_POOR_THRESHOLD: float = Field(default=50, ge=0, le=100)
    HEALTH_SCORE_MIN_EVALUATION_COVERAGE: float = Field(default=80, ge=0, le=100)
    AREAS_TO_FIX_ENABLED: bool = True
    AREAS_TO_FIX_MAX_ITEMS: int = Field(default=20, ge=1, le=100)
    ASSISTANT_ENABLED: bool = True
    ASSISTANT_MAX_HISTORY_MESSAGES: int = Field(default=10, ge=2, le=100)
    ASSISTANT_MAX_TOOL_CALLS: int = Field(default=5, ge=1, le=10)
    ASSISTANT_MAX_LLM_CALLS_PER_MESSAGE: int = Field(default=3, ge=0, le=3)
    ASSISTANT_MAX_CONTEXT_CHARS: int = Field(default=16000, ge=1000, le=32000)
    ASSISTANT_MAX_OUTPUT_TOKENS: int = Field(default=1500, ge=200, le=4000)
    ASSISTANT_REQUIRE_ACTION_APPROVAL: bool = True
    RETEST_ENABLED: bool = True
    RETEST_MAX_TEST_CASES: int = Field(default=10, ge=1, le=30)
    REPORTS_ENABLED: bool = True
    REPORT_MAX_SCREENSHOTS: int = Field(default=10, ge=0, le=20)

    @model_validator(mode="after")
    def validate_health_thresholds(self):
        if not (self.HEALTH_SCORE_POOR_THRESHOLD < self.HEALTH_SCORE_IMPROVEMENT_THRESHOLD < self.HEALTH_SCORE_HEALTHY_THRESHOLD):
            raise ValueError("Health score thresholds must be strictly increasing")
        return self

    APP_NAME: str = "Z-Test"
    APP_ENV: str = "development"
    APP_DEBUG: bool = True
    API_HOST: str = "127.0.0.1"
    API_PORT: int = Field(default=8000, ge=1, le=65535)

    # Database
    DATABASE_URL: str = "sqlite:///./ztest.db"

    # LLM / Groq
    GROQ_API_KEY: SecretStr = SecretStr("")
    GROQ_MODEL: str = "openai/gpt-oss-20b"
    LLM_TEMPERATURE: float = Field(default=0.0, ge=0.0, le=2.0)
    LLM_TIMEOUT_SECONDS: int = Field(default=60, ge=5, le=300)
    LLM_MAX_RETRIES: int = Field(default=1, ge=0, le=5)

    # Test planning & token optimisation
    PLANNING_MAX_LLM_CALLS: int = Field(default=5, ge=1, le=50)
    PLANNING_LLM_ENABLED: bool = True
    DEMO_SCRIPTED_LLM: bool = False
    PLANNING_MAX_TEST_CASES: int = Field(default=30, ge=1, le=200)
    PLANNING_MAX_STEPS_PER_TEST: int = Field(default=30, ge=1, le=100)
    PLANNING_MAX_CONTEXT_CHARS: int = Field(default=20000, ge=1000, le=100000)
    PLANNING_MAX_OUTPUT_TOKENS: int = Field(default=4096, ge=256, le=32768)
    PLANNING_CACHE_ENABLED: bool = True
    PLANNING_REQUIRE_APPROVAL: bool = True

    # Browser configuration
    BROWSER_HEADLESS: bool = True
    BROWSER_TIMEOUT_MS: int = Field(default=30000, ge=1000, le=300000)
    BROWSER_NAVIGATION_TIMEOUT_MS: int = Field(default=30000, ge=1000, le=300000)
    BROWSER_ACTION_TIMEOUT_MS: int = Field(default=10000, ge=250, le=120000)
    BROWSER_MAX_CONCURRENT_SESSIONS: int = Field(default=1, ge=1, le=20)
    BROWSER_SESSION_IDLE_TIMEOUT_SECONDS: int = Field(default=300, ge=10, le=86400)
    BROWSER_MAX_CONSOLE_EVENTS: int = Field(default=200, ge=10, le=5000)
    BROWSER_MAX_NETWORK_EVENTS: int = Field(default=200, ge=10, le=5000)
    BROWSER_OBSERVATION_MAX_TEXT_LENGTH: int = Field(default=4000, ge=200, le=50000)
    BROWSER_ALLOWED_ORIGINS: list[str] = Field(default_factory=list)
    BROWSER_ALLOW_LOCALHOST: bool = False
    BROWSER_DEV_API_ENABLED: bool = True

    # Website discovery configuration
    DISCOVERY_MAX_PAGES: int = Field(default=30, ge=1, le=500)
    DISCOVERY_MAX_DEPTH: int = Field(default=3, ge=0, le=20)
    DISCOVERY_MAX_DURATION_SECONDS: int = Field(default=300, ge=5, le=3600)
    DISCOVERY_MAX_ELEMENTS_PER_PAGE: int = Field(default=100, ge=5, le=1000)
    DISCOVERY_MAX_TEXT_LENGTH: int = Field(default=5000, ge=200, le=50000)
    DISCOVERY_ALLOW_EXTERNAL_LINKS: bool = False
    DISCOVERY_ALLOW_FORM_SUBMISSION: bool = False

    # Bounded agent execution limits
    AGENT_MAX_STEPS: int = Field(default=50, ge=1, le=500)
    AGENT_MAX_RETRIES: int = Field(default=2, ge=0, le=10)
    AGENT_MAX_LLM_CALLS: int = Field(default=5, ge=0, le=200)
    AGENT_MAX_EXECUTION_SECONDS: int = Field(default=600, ge=10, le=7200)
    AGENT_MAX_CONCURRENT_EXECUTIONS: int = Field(default=1, ge=1, le=20)
    AGENT_MAX_TEST_CASES_PER_EXECUTION: int = Field(default=30, ge=1, le=200)
    AGENT_CHECKPOINT_ENABLED: bool = True
    AGENT_APPROVAL_TIMEOUT_SECONDS: int = Field(default=300, ge=10, le=86400)
    AGENT_MAX_GRAPH_ITERATIONS: int = Field(default=500, ge=10, le=5000)

    # Test execution and assertion engine (Module 6)
    ASSERTION_DEFAULT_TIMEOUT_MS: int = Field(default=5000, ge=250, le=30000)
    ASSERTION_MAX_TIMEOUT_MS: int = Field(default=30000, ge=500, le=120000)
    ASSERTION_MAX_PER_TEST: int = Field(default=30, ge=1, le=200)
    EXECUTION_ISOLATION_MODE: Literal["per_test", "shared_session"] = "per_test"
    EXECUTION_CAPTURE_FAILURE_SCREENSHOT: bool = True
    EXECUTION_CAPTURE_SUCCESS_SCREENSHOT: bool = False
    EXECUTION_STOP_ON_CRITICAL_FAILURE: bool = True
    EXECUTION_CLEANUP_ENABLED: bool = True

    # Intelligent test data generation (Module 7)
    TEST_DATA_DEFAULT_LOCALE: str = "en_IN"
    TEST_DATA_DEFAULT_SEED: int = Field(default=42, ge=0, le=2**31 - 1)
    TEST_DATA_MAX_DATASETS_PER_TEST: int = Field(default=20, ge=1, le=200)
    TEST_DATA_MAX_COMBINATIONS: int = Field(default=100, ge=1, le=1000)
    TEST_DATA_MAX_VALUES_PER_FIELD: int = Field(default=20, ge=1, le=100)
    TEST_DATA_MAX_STRING_LENGTH: int = Field(default=1000, ge=16, le=20000)
    TEST_DATA_PAIRWISE_ENABLED: bool = True
    TEST_DATA_LLM_ENABLED: bool = False
    TEST_DATA_MAX_LLM_CALLS: int = Field(default=2, ge=0, le=20)
    TEST_DATA_REQUIRE_APPROVAL: bool = True
    TEST_DATA_UNIQUE_PREFIX: str = Field(default="ZTEST", min_length=1, max_length=24)

    # AI-Powered Self-Healing Engine (Module 8)
    HEALING_ENABLED: bool = True
    HEALING_MEMORY_ENABLED: bool = True
    HEALING_LLM_ENABLED: bool = False
    HEALING_AUTO_THRESHOLD: float = Field(default=0.90, ge=0.0, le=1.0)
    HEALING_LLM_THRESHOLD: float = Field(default=0.75, ge=0.0, le=1.0)
    HEALING_REVIEW_THRESHOLD: float = Field(default=0.60, ge=0.0, le=1.0)
    HEALING_MIN_SCORE_MARGIN: float = Field(default=0.10, ge=0.0, le=1.0)
    HEALING_MAX_CANDIDATES: int = Field(default=10, ge=1, le=100)
    HEALING_MAX_ATTEMPTS_PER_ACTION: int = Field(default=2, ge=1, le=10)
    HEALING_MAX_ATTEMPTS_PER_TEST: int = Field(default=5, ge=1, le=50)
    HEALING_MAX_ATTEMPTS_PER_EXECUTION: int = Field(default=10, ge=1, le=200)
    HEALING_MAX_LLM_CALLS: int = Field(default=2, ge=0, le=20)
    HEALING_MAX_DURATION_SECONDS: int = Field(default=30, ge=1, le=300)
    HEALING_REQUIRE_ASSERTION_VERIFICATION: bool = True
    HEALING_REQUIRE_APPROVAL_FOR_STATE_CHANGES: bool = True

    # Intelligent Evidence Collection (Module 9)
    EVIDENCE_ENABLED: bool = True
    EVIDENCE_SCREENSHOT_MODE: Literal[
        "failures_and_healing",
        "all_steps",
        "failures_only",
        "none",
    ] = "failures_and_healing"
    EVIDENCE_SCREENSHOT_FORMAT: Literal["png", "jpeg"] = "png"
    EVIDENCE_SCREENSHOT_FULL_PAGE_ON_FAILURE: bool = True
    EVIDENCE_SCREENSHOT_MASK_SENSITIVE: bool = True
    EVIDENCE_SCREENSHOT_MAX_WIDTH: int = Field(default=1920, ge=320, le=7680)
    EVIDENCE_SCREENSHOT_MAX_HEIGHT: int = Field(default=4000, ge=240, le=16384)
    EVIDENCE_VIDEO_ENABLED: bool = False
    EVIDENCE_VIDEO_RETAIN_ON_PASS: bool = False
    EVIDENCE_VIDEO_WIDTH: int = Field(default=1280, ge=320, le=3840)
    EVIDENCE_VIDEO_HEIGHT: int = Field(default=720, ge=240, le=2160)
    EVIDENCE_TRACE_ENABLED: bool = False
    EVIDENCE_TRACE_SCREENSHOTS: bool = True
    EVIDENCE_TRACE_SNAPSHOTS: bool = True
    EVIDENCE_TRACE_SOURCES: bool = False
    EVIDENCE_CONSOLE_MAX_EVENTS: int = Field(default=500, ge=10, le=10000)
    EVIDENCE_CONSOLE_CAPTURE_INFO_LOGS: bool = True
    EVIDENCE_NETWORK_MAX_EVENTS: int = Field(default=1000, ge=10, le=20000)
    EVIDENCE_NETWORK_CAPTURE_BODIES: bool = False
    EVIDENCE_NETWORK_MAX_BODY_BYTES: int = Field(default=2048, ge=128, le=65536)
    EVIDENCE_DOM_SNAPSHOT_MAX_BYTES: int = Field(default=65536, ge=1024, le=524288)
    EVIDENCE_DOM_SNAPSHOT_INCLUDE_RAW_HTML: bool = False
    EVIDENCE_TIMELINE_MAX_EVENTS: int = Field(default=2000, ge=50, le=20000)
    EVIDENCE_MAX_ARTIFACT_MB: float = Field(default=25.0, gt=0.0, le=512.0)
    EVIDENCE_MAX_EXECUTION_MB: float = Field(default=200.0, gt=0.0, le=2048.0)
    EVIDENCE_MAX_TOTAL_STORAGE_MB: float = Field(default=2048.0, gt=0.0, le=65536.0)
    EVIDENCE_RETENTION_DAYS: int = Field(default=14, ge=1, le=3650)
    EVIDENCE_RETENTION_FAILED_DAYS: int = Field(default=30, ge=1, le=3650)
    EVIDENCE_EXPORT_INCLUDE_RESTRICTED: bool = False

    # AI-Powered Root Cause Analysis (Module 10)
    RCA_ENABLED: bool = True
    RCA_RULE_ENGINE_ENABLED: bool = True
    RCA_LLM_ENABLED: bool = True
    RCA_MAX_LLM_CALLS_PER_FAILURE: int = Field(default=1, ge=0, le=10)
    RCA_MAX_LLM_CALLS_PER_EXECUTION: int = Field(default=10, ge=0, le=100)
    RCA_MAX_CONTEXT_CHARS: int = Field(default=12000, ge=1000, le=100000)
    RCA_MAX_OUTPUT_TOKENS: int = Field(default=1500, ge=200, le=8000)
    RCA_MAX_HYPOTHESES: int = Field(default=3, ge=1, le=10)
    RCA_TIMEOUT_SECONDS: int = Field(default=30, ge=1, le=300)
    RCA_CACHE_ENABLED: bool = True
    RCA_REQUIRE_EVIDENCE_REFERENCES: bool = True
    RCA_DUPLICATE_DETECTION_ENABLED: bool = True
    RCA_HUMAN_REVIEW_ENABLED: bool = True

    # Storage & logging
    STORAGE_DIR: str = "storage"
    LOG_LEVEL: str = "INFO"

    # CORS
    CORS_ORIGINS: list[str] = Field(default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"])

    # Security controls
    ALLOWED_TARGET_DOMAINS: list[str] = Field(default_factory=list)
    ALLOW_PRIVATE_NETWORK_TARGETS: bool = False

    @field_validator(
        "CORS_ORIGINS",
        "ALLOWED_TARGET_DOMAINS",
        "BROWSER_ALLOWED_ORIGINS",
        mode="before",
    )
    @classmethod
    def parse_string_list(cls, value: Any) -> list[str]:
        """Accept JSON arrays or comma-separated strings for list settings."""
        if value is None or value == "":
            return []
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("["):
                parsed = json.loads(stripped)
                return [str(item).strip() for item in parsed if str(item).strip()]
            return [item.strip() for item in stripped.split(",") if item.strip()]
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        raise ValueError("Expected a list of strings or a JSON/comma-separated string.")

    @field_validator("BROWSER_ALLOWED_ORIGINS")
    @classmethod
    def validate_allowed_origins(cls, origins: list[str]) -> list[str]:
        """Ensure configured browser target origins use valid http/https origin syntax."""
        normalized: list[str] = []
        for raw in origins:
            candidate = raw.rstrip("/")
            parsed = urlparse(candidate)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError(
                    f"Invalid BROWSER_ALLOWED_ORIGINS entry '{raw}': must use http:// or https:// with host."
                )
            if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
                raise ValueError(
                    f"Invalid BROWSER_ALLOWED_ORIGINS entry '{raw}': specify origin only (scheme://host[:port])."
                )
            normalized.append(f"{parsed.scheme.lower()}://{parsed.netloc.lower()}")
        return normalized

    @field_validator("LOG_LEVEL")
    @classmethod
    def normalize_log_level(cls, value: str) -> str:
        """Validate and normalize the log level string."""
        normalized = value.strip().upper()
        valid_levels = {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}
        if normalized not in valid_levels:
            raise ValueError(f"LOG_LEVEL must be one of {sorted(valid_levels)}")
        return normalized

    @model_validator(mode="after")
    def validate_environment_security_bounds(self) -> "Settings":
        """Enforce safe configuration invariants at startup."""
        env = self.APP_ENV.strip().lower()
        if env == "production":
            if self.BROWSER_ALLOW_LOCALHOST:
                raise ValueError(
                    "BROWSER_ALLOW_LOCALHOST cannot be enabled when APP_ENV=production."
                )
            if self.ALLOW_PRIVATE_NETWORK_TARGETS:
                raise ValueError(
                    "ALLOW_PRIVATE_NETWORK_TARGETS cannot be enabled when APP_ENV=production."
                )
        if self.DISCOVERY_ALLOW_EXTERNAL_LINKS and not self.BROWSER_ALLOWED_ORIGINS and not self.ALLOWED_TARGET_DOMAINS:
            # Module 2 security policies remain enforced on every navigation target.
            pass
        if self.ASSERTION_DEFAULT_TIMEOUT_MS > self.ASSERTION_MAX_TIMEOUT_MS:
            raise ValueError(
                "ASSERTION_DEFAULT_TIMEOUT_MS cannot exceed ASSERTION_MAX_TIMEOUT_MS."
            )
        if not self.TEST_DATA_DEFAULT_LOCALE.strip():
            raise ValueError("TEST_DATA_DEFAULT_LOCALE must not be empty.")
        if self.TEST_DATA_MAX_LLM_CALLS > self.AGENT_MAX_LLM_CALLS:
            raise ValueError(
                "TEST_DATA_MAX_LLM_CALLS cannot exceed AGENT_MAX_LLM_CALLS."
            )
        if not (
            0.0 <= self.HEALING_REVIEW_THRESHOLD <= self.HEALING_LLM_THRESHOLD <= self.HEALING_AUTO_THRESHOLD <= 1.0
        ):
            raise ValueError(
                "Healing thresholds must satisfy 0.0 <= HEALING_REVIEW_THRESHOLD <= HEALING_LLM_THRESHOLD <= HEALING_AUTO_THRESHOLD <= 1.0."
            )
        if self.HEALING_MAX_ATTEMPTS_PER_ACTION > self.HEALING_MAX_ATTEMPTS_PER_TEST:
            raise ValueError(
                "HEALING_MAX_ATTEMPTS_PER_ACTION cannot exceed HEALING_MAX_ATTEMPTS_PER_TEST."
            )
        if self.HEALING_MAX_ATTEMPTS_PER_TEST > self.HEALING_MAX_ATTEMPTS_PER_EXECUTION:
            raise ValueError(
                "HEALING_MAX_ATTEMPTS_PER_TEST cannot exceed HEALING_MAX_ATTEMPTS_PER_EXECUTION."
            )
        if self.HEALING_MAX_LLM_CALLS > self.AGENT_MAX_LLM_CALLS:
            raise ValueError(
                "HEALING_MAX_LLM_CALLS cannot exceed AGENT_MAX_LLM_CALLS."
            )
        if self.HEALING_MAX_DURATION_SECONDS > self.AGENT_MAX_EXECUTION_SECONDS:
            raise ValueError(
                "HEALING_MAX_DURATION_SECONDS cannot exceed AGENT_MAX_EXECUTION_SECONDS."
            )
        if self.EVIDENCE_MAX_ARTIFACT_MB > self.EVIDENCE_MAX_EXECUTION_MB:
            raise ValueError(
                "EVIDENCE_MAX_ARTIFACT_MB cannot exceed EVIDENCE_MAX_EXECUTION_MB."
            )
        if self.EVIDENCE_MAX_EXECUTION_MB > self.EVIDENCE_MAX_TOTAL_STORAGE_MB:
            raise ValueError(
                "EVIDENCE_MAX_EXECUTION_MB cannot exceed EVIDENCE_MAX_TOTAL_STORAGE_MB."
            )
        if self.EVIDENCE_RETENTION_FAILED_DAYS < self.EVIDENCE_RETENTION_DAYS:
            raise ValueError(
                "EVIDENCE_RETENTION_FAILED_DAYS cannot be shorter than EVIDENCE_RETENTION_DAYS."
            )
        if self.RCA_MAX_LLM_CALLS_PER_FAILURE > self.RCA_MAX_LLM_CALLS_PER_EXECUTION:
            raise ValueError(
                "RCA_MAX_LLM_CALLS_PER_FAILURE cannot exceed RCA_MAX_LLM_CALLS_PER_EXECUTION."
            )
        if self.RCA_TIMEOUT_SECONDS > self.AGENT_MAX_EXECUTION_SECONDS:
            raise ValueError(
                "RCA_TIMEOUT_SECONDS cannot exceed AGENT_MAX_EXECUTION_SECONDS."
            )
        return self

    @property
    def is_browser_dev_api_enabled(self) -> bool:
        """Return True only when running in development/testing with dev API enabled."""
        return (
            self.APP_ENV.strip().lower() in {"development", "testing"}
            and self.BROWSER_DEV_API_ENABLED
        )

    @property
    def storage_root(self) -> Path:
        """Return the resolved root storage directory path."""
        path = Path(self.STORAGE_DIR)
        if path.is_absolute():
            return path
        return (BACKEND_DIR / path).resolve()

    @property
    def storage_subdirs(self) -> dict[str, Path]:
        """Return resolved paths for all evidence and artifact directories."""
        root = self.storage_root
        return {
            "screenshots": root / "screenshots",
            "reports": root / "reports",
            "traces": root / "traces",
            "recordings": root / "recordings",
        }


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
