"""
HemDov Infrastructure Settings

Configuration management for DSPy modules and adapters.
"""

import os
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Feature flags for NLaC pipeline (imported but kept separate)
from hemdov.infrastructure.config.feature_flags import FeatureFlags


def _is_allowed_bind_host(host: str) -> bool:
    """Return True only for IPv4 loopback and localhost bind hosts."""
    return host.strip().lower() in {"127.0.0.1", "localhost"}


def is_allowed_bind_host(host: str) -> bool:
    """Public helper matching Starlette's TrustedHost loopback contract."""
    return _is_allowed_bind_host(host)


class Settings(BaseSettings):
    """Global settings for HemDov DSPy integration."""

    # LLM Provider Settings
    LLM_PROVIDER: str = "ollama"  # ollama, gemini, deepseek, openai, anthropic
    LLM_MODEL: str = "hf.co/mradermacher/Novaeus-Promptist-7B-Instruct-i1-GGUF:Q5_K_M"
    LLM_BASE_URL: str | None = "http://localhost:11434"
    LLM_API_KEY: SecretStr | None = None
    GEMINI_API_KEY: SecretStr | None = None
    DEEPSEEK_API_KEY: SecretStr | None = None
    DEEPSEEK_API_BASE: str | None = None
    OPENAI_API_KEY: SecretStr | None = None
    ANTHROPIC_API_KEY: SecretStr | None = None
    HEMDOV_ANTHROPIC_API_KEY: SecretStr | None = None

    # DSPy Settings
    DSPY_MAX_BOOTSTRAPPED_DEMOS: int = 5
    DSPY_MAX_LABELED_DEMOS: int = 3
    DSPY_COMPILED_PATH: str | None = None

    # Few-Shot Settings
    # USE_KNN_FEWSHOT is an alias for DSPY_FEWSHOT_ENABLED for backward compatibility
    # USE_KNN_FEWSHOT takes precedence if both are set
    USE_KNN_FEWSHOT: bool = True
    DSPY_FEWSHOT_ENABLED: bool = False
    DSPY_FEWSHOT_TRAINSET_PATH: str | None = None
    DSPY_FEWSHOT_K: int = 3
    DSPY_FEWSHOT_COMPILED_PATH: str | None = "models/prompt_improver_fewshot.json"

    def get_fewshot_enabled(self) -> bool:
        """Get the few-shot enabled flag, checking both USE_KNN_FEWSHOT and DSPY_FEWSHOT_ENABLED.

        USE_KNN_FEWSHOT takes precedence if both are set.

        Returns:
            True if few-shot learning should be enabled
        """
        if self.USE_KNN_FEWSHOT:
            return True
        return self.DSPY_FEWSHOT_ENABLED

    # Execution engine & direct-engine profile settings
    EXECUTION_ENGINE: Literal["dspy", "direct"] = "dspy"
    LLM_PROFILES_PATH: str | None = None
    LLM_DEFAULT_PROFILE: str | None = None
    PROMPT_BUNDLE_PATH: str | None = None
    PROMPT_BUNDLE_SHA256: str | None = None
    PROMPT_BUNDLE_MAX_DEMOS: int = Field(default=2, ge=0, le=5)
    PERSISTENCE_TIMEOUT_SECONDS: float = Field(
        default=2.0, gt=0.0, allow_inf_nan=False
    )
    INFERENCE_BREAKER_MAX_FAILURES: int = Field(default=5, ge=1)
    INFERENCE_BREAKER_COOLDOWN_SECONDS: float = Field(
        default=60.0, gt=0.0, allow_inf_nan=False
    )

    # API Settings
    API_HOST: str = "127.0.0.1"
    API_PORT: int = 8001
    API_RELOAD: bool = True
    ALLOW_NON_LOOPBACK_BIND: bool = False
    CORS_ORIGINS: str = "http://localhost:8001,http://127.0.0.1:8001"

    # Quality Settings
    MIN_CONFIDENCE_THRESHOLD: float = 0.7
    MAX_LATENCY_MS: int = 30000

    # SQLite Persistence Settings
    SQLITE_ENABLED: bool = True
    SQLITE_DB_PATH: str = "data/prompt_history.db"
    SQLITE_POOL_SIZE: int = 1
    SQLITE_RETENTION_DAYS: int = 30
    SQLITE_AUTO_CLEANUP: bool = True
    SQLITE_WAL_MODE: bool = True

    def __init__(self, **values):
        # HEMDOV_DISABLE_DOTENV is the app-owned dotenv suppression flag.
        # PYTHON_DOTENV_DISABLED is strictly for third-party dependencies and
        # must never be consulted here. Forced assignment prevents an explicit
        # _env_file=".env" argument from bypassing offline suppression.
        if os.getenv("HEMDOV_DISABLE_DOTENV") == "1":
            values["_env_file"] = None
        super().__init__(**values)

    def get_secret(self, name: str) -> str | None:
        """Return an unwrapped plaintext secret, or None when absent/empty."""
        value = getattr(self, name, None)
        if value is None:
            return None
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        if not isinstance(value, str):
            value = str(value)
        if not value.strip():
            return None
        return value

    def resolve_api_key(self, *names: str) -> str | None:
        """Return the first non-empty secret among the supplied field names."""
        for name in names:
            secret = self.get_secret(name)
            if secret is not None:
                return secret
        return None

    def parsed_cors_origins(self) -> list[str]:
        """Parse comma-separated CORS origins, dropping empty entries."""
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]

    def is_allowed_bind_host(self, host: str) -> bool:
        """Return True only for IPv4 loopback and localhost bind hosts."""
        return _is_allowed_bind_host(host)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",  # Allow extra env vars (e.g., LANGCHAIN_API_KEY)
    )


# Global settings instance
settings = Settings()
