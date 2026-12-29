"""Provider profile configuration loading, validation and secret resolution."""

from __future__ import annotations

import ipaddress
import json
import logging
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import SplitResult, urlsplit

import httpx
import idna
from dotenv import dotenv_values
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StrictBool,
    StrictInt,
    ValidationError,
    field_validator,
)

from hemdov.domain.errors import ProfileConfigError
from hemdov.domain.value_objects.model_spec import (
    PROFILE_ID_PATTERN,
    ModelSpec,
    ProviderProtocol,
)
from hemdov.infrastructure.config import Settings

logger = logging.getLogger(__name__)

API_KEY_ENV_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
CANONICAL_DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_API_KEY_ENV = "DEEPSEEK_API_KEY"
DEEPSEEK_MAX_TOKENS = 2000

_RESERVED_EXTRA_BODY_KEYS = frozenset(
    {
        "model",
        "messages",
        "n",
        "max_tokens",
        "temperature",
        "stream",
        "tools",
        "tool_choice",
        "response_format",
    }
)
_SECRET_KEY_NAMES = frozenset(
    {
        "api_key",
        "apikey",
        "secret",
        "token",
        "password",
        "authorization",
        "headers",
        "x-api-key",
        "bearer",
    }
)
_SECRET_MARKERS = ("sk-", "lsv2_", "bearer ")


@dataclass(frozen=True)
class TransportPolicy:
    """Single-shot transport guarantees shared by every direct-engine adapter."""

    connect_timeout: float = 10.0
    read_timeout: float = 60.0
    write_timeout: float = 10.0
    pool_timeout: float = 5.0
    max_retries: int = 0
    follow_redirects: bool = False
    trust_env: bool = False

    def __post_init__(self) -> None:
        if self.max_retries != 0:
            raise ValueError("TransportPolicy requires max_retries == 0")
        if self.follow_redirects is not False:
            raise ValueError("TransportPolicy requires follow_redirects is False")
        if self.trust_env is not False:
            raise ValueError("TransportPolicy requires trust_env is False")


@dataclass(frozen=True)
class ProviderProfileConfig:
    """Resolved provider profile configuration (secret values wrapped)."""

    spec: ModelSpec
    base_url: str
    api_key_env: str | None = None
    api_key: SecretStr | None = None
    api_key_env_fallbacks: tuple[str, ...] = ()
    available: bool = False
    transport_policy: TransportPolicy = field(default_factory=TransportPolicy)
    extra_body: dict[str, Any] = field(default_factory=dict)
    proxy_url: str | None = None

    @property
    def strict_deepseek_policy(self) -> bool:
        return self.spec.provider == "deepseek"

    @property
    def model_spec(self) -> ModelSpec:
        return self.spec

    @property
    def profile_id(self) -> str:
        return self.spec.profile_id

    @property
    def provider(self) -> str:
        return self.spec.provider

    @property
    def model(self) -> str:
        return self.spec.model

    @property
    def protocol(self) -> ProviderProtocol:
        return self.spec.protocol

    @property
    def temperature(self) -> float:
        return self.spec.temperature

    @property
    def max_tokens(self) -> int:
        return self.spec.max_tokens

    @property
    def supports_json_mode(self) -> bool:
        return self.spec.supports_json_mode

    def __repr__(self) -> str:
        masked_extra_body = {str(key): "[REDACTED]" for key in self.extra_body}
        masked_api_key = "[REDACTED]" if self.api_key is not None else None
        masked_proxy = "[REDACTED]" if self.proxy_url is not None else None
        return (
            "ProviderProfileConfig("
            f"profile_id={self.spec.profile_id!r}, "
            f"provider={self.spec.provider!r}, "
            f"model={self.spec.model!r}, "
            f"protocol={self.spec.protocol.value!r}, "
            f"base_url={self.base_url!r}, "
            f"api_key_env={self.api_key_env!r}, "
            f"api_key={masked_api_key!r}, "
            f"api_key_env_fallbacks={self.api_key_env_fallbacks!r}, "
            f"available={self.available!r}, "
            f"transport_policy={self.transport_policy!r}, "
            f"extra_body={masked_extra_body!r}, "
            f"proxy_url={masked_proxy!r})"
        )


@dataclass(frozen=True)
class LoadedProfiles:
    """Ordered configured profiles plus the resolved default profile id."""

    default_profile_id: str | None
    profiles: tuple[ProviderProfileConfig, ...]


class _ProfileJson(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    provider: str
    protocol: ProviderProtocol
    model: str
    base_url: str
    api_key_env: str | None = None
    temperature: float | None = None
    max_tokens: StrictInt = 2000
    supports_json_mode: StrictBool = True
    extra_body: dict[str, Any] = Field(default_factory=dict)
    proxy_url: str | None = None

    @field_validator("temperature", mode="before")
    @classmethod
    def _reject_bool_temperature(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("temperature must be a number")
        return value


class _ProfilesFileJson(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_profile: str | None = None
    profiles: list[_ProfileJson]


def _format_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for error in exc.errors():
        loc = ".".join(str(part) for part in error.get("loc", ())) or "<root>"
        error_type = str(error.get("type", "validation_error"))
        parts.append(f"{loc}: {error_type}")
    return "Invalid LLM profile configuration: " + "; ".join(parts)


def _validate_profile_id(profile_id: str) -> None:
    if not isinstance(profile_id, str) or not PROFILE_ID_PATTERN.fullmatch(profile_id):
        raise ProfileConfigError("Profile id must match ^[a-z0-9][a-z0-9_-]{0,63}$")


def _validate_hostname_idna(
    hostname: str, *, profile_id: str, field_name: str
) -> None:
    try:
        ipaddress.ip_address(hostname)
        return
    except ValueError:
        pass
    normalized = hostname.lower()
    stripped = normalized[:-1] if normalized.endswith(".") else normalized
    if not stripped or len(stripped) > 253:
        raise ProfileConfigError(f"Profile {profile_id!r}: invalid {field_name}")
    for label in stripped.split("."):
        if not label or len(label) > 63:
            raise ProfileConfigError(f"Profile {profile_id!r}: invalid {field_name}")
        if label.startswith("xn--") or not label.isascii():
            try:
                encoded = idna.encode(label)
                idna.decode(encoded)
            except (idna.IDNAError, ValueError, UnicodeError):
                raise ProfileConfigError(
                    f"Profile {profile_id!r}: invalid {field_name}"
                ) from None


def _validate_base_url(base_url: str, *, profile_id: str) -> tuple[SplitResult, str]:
    if (
        not isinstance(base_url, str)
        or not base_url
        or base_url != base_url.strip()
        or any(ch.isspace() for ch in base_url)
    ):
        raise ProfileConfigError(f"Profile {profile_id!r}: invalid base_url")
    if "?" in base_url or "#" in base_url:
        raise ProfileConfigError(
            f"Profile {profile_id!r}: base_url must not contain query strings or fragments"
        )
    try:
        parsed = urlsplit(base_url)
    except ValueError:
        raise ProfileConfigError(f"Profile {profile_id!r}: invalid base_url") from None
    try:
        _ = httpx.URL(base_url).host
    except (httpx.InvalidURL, ValueError, UnicodeError):
        raise ProfileConfigError(f"Profile {profile_id!r}: invalid base_url") from None
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ProfileConfigError(
            f"Profile {profile_id!r}: base_url must not embed credentials"
        )
    if parsed.scheme not in ("http", "https"):
        raise ProfileConfigError(
            f"Profile {profile_id!r}: base_url must use http or https"
        )
    hostname = parsed.hostname
    if not hostname:
        raise ProfileConfigError(
            f"Profile {profile_id!r}: base_url must include a hostname"
        )
    try:
        port = parsed.port
    except ValueError:
        raise ProfileConfigError(
            f"Profile {profile_id!r}: invalid base_url port"
        ) from None
    if port is not None and not (1 <= port <= 65535):
        raise ProfileConfigError(
            f"Profile {profile_id!r}: invalid base_url port"
        )
    normalized_host = hostname.lower()
    _validate_hostname_idna(hostname, profile_id=profile_id, field_name="base_url")
    if parsed.scheme == "http" and normalized_host not in LOOPBACK_HOSTS:
        raise ProfileConfigError(
            f"Profile {profile_id!r}: http base_url is only allowed for loopback hosts"
        )
    return parsed, normalized_host


def _validate_proxy_url(proxy_url: str | None, *, profile_id: str) -> None:
    if proxy_url is None:
        return
    if (
        not isinstance(proxy_url, str)
        or not proxy_url
        or proxy_url != proxy_url.strip()
        or any(ch.isspace() for ch in proxy_url)
    ):
        raise ProfileConfigError(f"Profile {profile_id!r}: invalid proxy_url")
    try:
        parsed = urlsplit(proxy_url)
    except ValueError:
        raise ProfileConfigError(f"Profile {profile_id!r}: invalid proxy_url") from None
    try:
        _ = httpx.URL(proxy_url).host
    except (httpx.InvalidURL, ValueError, UnicodeError):
        raise ProfileConfigError(f"Profile {profile_id!r}: invalid proxy_url") from None
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ProfileConfigError(
            f"Profile {profile_id!r}: proxy_url must not embed credentials"
        )
    if parsed.scheme not in ("http", "https"):
        raise ProfileConfigError(
            f"Profile {profile_id!r}: proxy_url must use http or https"
        )
    if not parsed.hostname:
        raise ProfileConfigError(
            f"Profile {profile_id!r}: proxy_url must include a hostname"
        )
    try:
        port = parsed.port
    except ValueError:
        raise ProfileConfigError(
            f"Profile {profile_id!r}: invalid proxy_url port"
        ) from None
    if port is not None and not (1 <= port <= 65535):
        raise ProfileConfigError(
            f"Profile {profile_id!r}: invalid proxy_url port"
        )
    _validate_hostname_idna(
        parsed.hostname, profile_id=profile_id, field_name="proxy_url"
    )


def _scan_extra_body_value(
    value: Any,
    *,
    profile_id: str,
    path: str,
) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise ProfileConfigError(
            f"Profile {profile_id!r}: extra_body contains non-finite number at {path}"
        )
    if isinstance(value, Mapping):
        for key, item in value.items():
            key_text = str(key)
            key_lower = key_text.lower()
            if key_lower in _SECRET_KEY_NAMES or any(
                marker in key_lower for marker in _SECRET_MARKERS
            ):
                raise ProfileConfigError(
                    f"Profile {profile_id!r}: extra_body contains disallowed "
                    f"secret key at {path}"
                )
            _scan_extra_body_value(
                item,
                profile_id=profile_id,
                path=f"{path}.{key_text}",
            )
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _scan_extra_body_value(
                item,
                profile_id=profile_id,
                path=f"{path}[{index}]",
            )
    elif isinstance(value, str):
        lowered = value.lower()
        if any(marker in lowered for marker in _SECRET_MARKERS):
            raise ProfileConfigError(
                f"Profile {profile_id!r}: extra_body contains disallowed "
                f"secret marker at {path}"
            )


def _validate_extra_body(
    extra_body: dict[str, Any],
    *,
    profile_id: str,
    protocol: ProviderProtocol,
    strict_deepseek_policy: bool,
) -> None:
    if not isinstance(extra_body, dict):
        raise ProfileConfigError(f"Profile {profile_id!r}: extra_body must be an object")

    reserved = set(_RESERVED_EXTRA_BODY_KEYS)
    if strict_deepseek_policy:
        reserved.add("thinking")
    if protocol is ProviderProtocol.OLLAMA:
        reserved.update({"format", "options"})

    for key in extra_body:
        key_text = str(key)
        if key_text in reserved:
            raise ProfileConfigError(
                f"Profile {profile_id!r}: extra_body reserved key "
                f"{key_text!r} is not allowed"
            )

    _scan_extra_body_value(extra_body, profile_id=profile_id, path="extra_body")


class _DotenvSnapshot:
    """Lazily read ``.env`` at most once per ``load_profiles`` call."""

    def __init__(self) -> None:
        self._loaded = False
        self._values: dict[str, str | None] = {}

    def get(self, name: str) -> str | None:
        if not self._loaded:
            self._loaded = True
            self._values = self._load()
        value = self._values.get(name)
        return value if isinstance(value, str) else None

    @staticmethod
    def _load() -> dict[str, str | None]:
        if os.environ.get("HEMDOV_DISABLE_DOTENV") == "1":
            return {}
        env_path = Path(".env")
        if not env_path.is_file():
            return {}
        try:
            return dict(dotenv_values(env_path))
        except (OSError, ValueError):
            logger.warning("event=dotenv_snapshot_unreadable")
            return {}


def _resolve_secret(
    candidates: tuple[str, ...],
    *,
    settings: Settings,
    dotenv_snapshot: _DotenvSnapshot,
) -> str | None:
    for name in candidates:
        settings_value = settings.get_secret(name)
        if settings_value is not None and settings_value.strip():
            return settings_value
        env_value = os.environ.get(name)
        if env_value is not None and env_value.strip():
            return env_value
        dotenv_value = dotenv_snapshot.get(name)
        if dotenv_value is not None and dotenv_value.strip():
            return dotenv_value
    return None


def _is_locally_valid_secret(value: str, *, strict_deepseek_policy: bool) -> bool:
    if not value or not value.strip():
        return False
    if any(ch.isspace() for ch in value):
        return False
    if not all(0x21 <= ord(ch) <= 0x7E for ch in value):
        return False
    return not (strict_deepseek_policy and not value.startswith("sk-"))


def _build_profile(
    *,
    profile_id: str,
    provider: str,
    protocol: ProviderProtocol,
    model: str,
    base_url: str,
    api_key_env: str | None,
    temperature: float,
    max_tokens: int,
    supports_json_mode: bool,
    extra_body: dict[str, Any],
    proxy_url: str | None,
    api_key_env_fallbacks: tuple[str, ...],
    settings: Settings,
    dotenv_snapshot: _DotenvSnapshot,
) -> ProviderProfileConfig:
    _validate_profile_id(profile_id)

    try:
        spec = ModelSpec(
            profile_id=profile_id,
            provider=provider,
            model=model,
            protocol=protocol,
            temperature=temperature,
            max_tokens=max_tokens,
            supports_json_mode=supports_json_mode,
        )
    except ValueError as exc:
        raise ProfileConfigError(f"Profile {profile_id!r}: {exc}") from None

    strict_deepseek_policy = spec.provider == "deepseek"

    if spec.protocol is ProviderProtocol.OLLAMA:
        if spec.provider != "ollama":
            raise ProfileConfigError(
                f"Profile {spec.profile_id!r}: protocol 'ollama' requires provider 'ollama'"
            )
        if api_key_env is not None:
            raise ProfileConfigError(
                f"Profile {spec.profile_id!r}: protocol 'ollama' requires api_key_env to be null"
            )
    elif spec.provider == "ollama":
        raise ProfileConfigError(
            f"Profile {spec.profile_id!r}: provider 'ollama' requires protocol 'ollama'"
        )

    _parsed, normalized_host = _validate_base_url(base_url, profile_id=spec.profile_id)
    is_loopback = normalized_host in LOOPBACK_HOSTS

    if api_key_env is not None:
        if not isinstance(api_key_env, str) or not API_KEY_ENV_PATTERN.fullmatch(
            api_key_env
        ):
            raise ProfileConfigError(
                f"Profile {spec.profile_id!r}: api_key_env must match "
                "^[A-Z][A-Z0-9_]{1,63}$"
            )
    elif spec.protocol is ProviderProtocol.OPENAI_COMPATIBLE and not is_loopback:
        raise ProfileConfigError(
            f"Profile {spec.profile_id!r}: non-loopback openai_compatible profile "
            "requires api_key_env"
        )

    _validate_proxy_url(proxy_url, profile_id=spec.profile_id)
    _validate_extra_body(
        extra_body,
        profile_id=spec.profile_id,
        protocol=spec.protocol,
        strict_deepseek_policy=strict_deepseek_policy,
    )

    if strict_deepseek_policy:
        if spec.supports_json_mode is not True:
            raise ProfileConfigError(
                f"Profile {spec.profile_id!r}: deepseek profiles require supports_json_mode=true"
            )
        if spec.model != "deepseek-flash":
            raise ProfileConfigError(
                f"Profile {spec.profile_id!r}: deepseek profiles require model 'deepseek-flash'"
            )
        if base_url.rstrip("/") != CANONICAL_DEEPSEEK_BASE_URL:
            raise ProfileConfigError(
                f"Profile {spec.profile_id!r}: deepseek profiles require the canonical "
                "https://api.deepseek.com base_url"
            )
        if api_key_env != DEEPSEEK_API_KEY_ENV:
            raise ProfileConfigError(
                f"Profile {spec.profile_id!r}: deepseek profiles require "
                "api_key_env 'DEEPSEEK_API_KEY'"
            )
        if not 1 <= spec.max_tokens <= DEEPSEEK_MAX_TOKENS:
            raise ProfileConfigError(
                f"Profile {spec.profile_id!r}: deepseek profiles require "
                f"1 <= max_tokens <= {DEEPSEEK_MAX_TOKENS}"
            )

    api_key: SecretStr | None
    available: bool
    if api_key_env is None:
        api_key = None
        available = True
    else:
        candidates = (api_key_env, *api_key_env_fallbacks)
        resolved_value = _resolve_secret(
            candidates,
            settings=settings,
            dotenv_snapshot=dotenv_snapshot,
        )
        if resolved_value is None:
            logger.warning(
                "event=profile_unavailable profile_id=%s provider=%s reason=missing_secret",
                spec.profile_id,
                spec.provider,
            )
            api_key = None
            available = False
        elif not _is_locally_valid_secret(
            resolved_value, strict_deepseek_policy=strict_deepseek_policy
        ):
            logger.warning(
                "event=profile_unavailable profile_id=%s provider=%s reason=malformed_secret",
                spec.profile_id,
                spec.provider,
            )
            api_key = None
            available = False
        else:
            api_key = SecretStr(resolved_value)
            available = True

    return ProviderProfileConfig(
        spec=spec,
        base_url=base_url,
        api_key_env=api_key_env,
        api_key=api_key,
        api_key_env_fallbacks=api_key_env_fallbacks,
        available=available,
        transport_policy=TransportPolicy(),
        extra_body=dict(extra_body),
        proxy_url=proxy_url,
    )


def _load_from_file(
    settings: Settings,
    dotenv_snapshot: _DotenvSnapshot,
) -> LoadedProfiles:
    path = Path(settings.LLM_PROFILES_PATH or "")
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise ProfileConfigError(
            "LLM profiles file is missing or unreadable"
        ) from None

    try:
        raw_data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ProfileConfigError(
            f"Invalid JSON in LLM profiles file at line {exc.lineno} column {exc.colno}"
        ) from None
    except (ValueError, RecursionError):
        raise ProfileConfigError("Invalid JSON in LLM profiles file") from None

    try:
        parsed = _ProfilesFileJson.model_validate(raw_data)
    except ValidationError as exc:
        raise ProfileConfigError(_format_validation_error(exc)) from None

    if not parsed.profiles:
        raise ProfileConfigError("LLM profiles file must define at least one profile")

    configs: list[ProviderProfileConfig] = []
    seen_ids: set[str] = set()
    for item in parsed.profiles:
        _validate_profile_id(item.id)
        if item.id in seen_ids:
            raise ProfileConfigError(f"Duplicate profile id: {item.id!r}")
        seen_ids.add(item.id)

        temperature = (
            item.temperature
            if item.temperature is not None
            else (0.1 if item.protocol is ProviderProtocol.OLLAMA else 0.0)
        )
        config = _build_profile(
            profile_id=item.id,
            provider=item.provider,
            protocol=item.protocol,
            model=item.model,
            base_url=item.base_url,
            api_key_env=item.api_key_env,
            temperature=temperature,
            max_tokens=item.max_tokens,
            supports_json_mode=item.supports_json_mode,
            extra_body=item.extra_body,
            proxy_url=item.proxy_url,
            api_key_env_fallbacks=(),
            settings=settings,
            dotenv_snapshot=dotenv_snapshot,
        )
        configs.append(config)

    if settings.LLM_DEFAULT_PROFILE is not None:
        _validate_profile_id(settings.LLM_DEFAULT_PROFILE)
        default_id = settings.LLM_DEFAULT_PROFILE
    elif parsed.default_profile is not None:
        _validate_profile_id(parsed.default_profile)
        default_id = parsed.default_profile
    else:
        raise ProfileConfigError(
            "default_profile is required when loading LLM_PROFILES_PATH"
        )

    if default_id not in seen_ids:
        raise ProfileConfigError(
            f"default_profile {default_id!r} is not present in profiles"
        )

    return LoadedProfiles(
        default_profile_id=default_id,
        profiles=tuple(configs),
    )


def _synthesize_single_profile(
    settings: Settings,
    dotenv_snapshot: _DotenvSnapshot,
) -> LoadedProfiles:
    provider = (
        settings.LLM_PROVIDER.strip().lower()
        if isinstance(settings.LLM_PROVIDER, str)
        else ""
    )
    profile_id = settings.LLM_DEFAULT_PROFILE or "default"
    _validate_profile_id(profile_id)

    base_url_explicit = "LLM_BASE_URL" in settings.model_fields_set
    llm_base_url = settings.LLM_BASE_URL

    api_key_env_fallbacks: tuple[str, ...] = ()
    if provider == "ollama":
        protocol = ProviderProtocol.OLLAMA
        base_url = settings.LLM_BASE_URL or "http://localhost:11434"
        api_key_env: str | None = None
        temperature = 0.1
    elif provider == "deepseek":
        protocol = ProviderProtocol.OPENAI_COMPATIBLE
        deepseek_base = settings.DEEPSEEK_API_BASE
        if isinstance(deepseek_base, str) and deepseek_base.strip():
            base_url = deepseek_base
        elif (
            base_url_explicit
            and isinstance(llm_base_url, str)
            and llm_base_url.strip()
        ):
            base_url = llm_base_url
        else:
            base_url = CANONICAL_DEEPSEEK_BASE_URL
        api_key_env = DEEPSEEK_API_KEY_ENV
        temperature = 0.0
    elif provider == "openai":
        protocol = ProviderProtocol.OPENAI_COMPATIBLE
        if (
            base_url_explicit
            and isinstance(llm_base_url, str)
            and llm_base_url.strip()
        ):
            base_url = llm_base_url
        else:
            base_url = "https://api.openai.com/v1"
        api_key_env = "OPENAI_API_KEY"
        api_key_env_fallbacks = ("LLM_API_KEY",)
        temperature = 0.0
    elif provider in ("anthropic", "gemini"):
        raise ProfileConfigError(
            "Native provider profiles are not supported by the direct engine. "
            "Configure an OpenAI-compatible gateway profile in LLM_PROFILES_PATH "
            "or keep EXECUTION_ENGINE=dspy."
        )
    else:
        raise ProfileConfigError(
            "Unsupported LLM_PROVIDER for the direct engine. Configure a supported "
            "provider or use LLM_PROFILES_PATH."
        )

    config = _build_profile(
        profile_id=profile_id,
        provider=provider,
        protocol=protocol,
        model=settings.LLM_MODEL,
        base_url=base_url,
        api_key_env=api_key_env,
        temperature=temperature,
        max_tokens=2000,
        supports_json_mode=True,
        extra_body={},
        proxy_url=None,
        api_key_env_fallbacks=api_key_env_fallbacks,
        settings=settings,
        dotenv_snapshot=dotenv_snapshot,
    )
    return LoadedProfiles(
        default_profile_id=profile_id,
        profiles=(config,),
    )


def load_profiles(settings: Settings) -> LoadedProfiles:
    """Pure/idempotent profile loader; never mutates ``os.environ``."""
    dotenv_snapshot = _DotenvSnapshot()
    if settings.LLM_PROFILES_PATH is not None:
        return _load_from_file(settings, dotenv_snapshot)
    return _synthesize_single_profile(settings, dotenv_snapshot)
