"""Unit tests for provider profile loading, validation and secret resolution."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from hemdov.domain.errors import ProfileConfigError
from hemdov.domain.value_objects.model_spec import ProviderProtocol
from hemdov.infrastructure.config import Settings
from hemdov.infrastructure.llm import profile_loader as profile_loader_module
from hemdov.infrastructure.llm.ollama_adapter import OllamaAdapter
from hemdov.infrastructure.llm.openai_compatible_adapter import OpenAICompatibleAdapter
from hemdov.infrastructure.llm.profile_loader import (
    LoadedProfiles,
    ProviderProfileConfig,
    TransportPolicy,
    load_profiles,
)
from hemdov.infrastructure.llm.provider_registry import ProviderRegistry

ENV_KEYS_TO_CLEAR = (
    "LLM_PROVIDER",
    "LLM_MODEL",
    "LLM_BASE_URL",
    "LLM_PROFILES_PATH",
    "LLM_DEFAULT_PROFILE",
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_API_BASE",
    "OPENAI_API_KEY",
    "LLM_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "MY_CUSTOM_KEY",
    "OLLAMA_KEY",
    "EXECUTION_ENGINE",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ENV_KEYS_TO_CLEAR:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HEMDOV_DISABLE_DOTENV", "1")


def _write_profiles(tmp_path: Path, payload: dict[str, Any]) -> str:
    path = tmp_path / "profiles.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


def _loopback_entry(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": "local-vllm",
        "provider": "custom",
        "protocol": "openai_compatible",
        "model": "synthetic-local-model",
        "base_url": "http://127.0.0.1:8000/v1",
        "api_key_env": None,
        "temperature": 0.0,
        "max_tokens": 512,
        "supports_json_mode": True,
        "extra_body": {},
        "proxy_url": None,
    }
    entry.update(overrides)
    return entry


def _deepseek_entry(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": "deepseek-flash",
        "provider": "deepseek",
        "protocol": "openai_compatible",
        "model": "deepseek-flash",
        "base_url": "https://api.deepseek.com",
        "api_key_env": "DEEPSEEK_API_KEY",
        "temperature": 0.0,
        "max_tokens": 2000,
        "supports_json_mode": True,
        "extra_body": {},
        "proxy_url": None,
    }
    entry.update(overrides)
    return entry


def _ollama_entry(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": "local-ollama",
        "provider": "ollama",
        "protocol": "ollama",
        "model": "qwen3:8b",
        "base_url": "http://localhost:11434",
        "api_key_env": None,
        "temperature": 0.1,
        "max_tokens": 2000,
        "supports_json_mode": True,
        "extra_body": {},
        "proxy_url": None,
    }
    entry.update(overrides)
    return entry


def _payload(*entries: dict[str, Any], default_profile: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"profiles": list(entries)}
    if default_profile is not None:
        payload["default_profile"] = default_profile
    return payload


def test_settings_direct_engine_defaults_and_validation() -> None:
    assert Settings.model_fields["EXECUTION_ENGINE"].default == "dspy"
    assert Settings().EXECUTION_ENGINE == "dspy"
    assert Settings.model_fields["LLM_PROFILES_PATH"].default is None
    assert Settings.model_fields["LLM_DEFAULT_PROFILE"].default is None
    assert Settings.model_fields["PERSISTENCE_TIMEOUT_SECONDS"].default == 2.0
    assert Settings.model_fields["INFERENCE_BREAKER_MAX_FAILURES"].default == 5
    assert Settings.model_fields["INFERENCE_BREAKER_COOLDOWN_SECONDS"].default == 60.0

    # Existing security controls remain untouched.
    assert Settings.model_fields["API_HOST"].default == "127.0.0.1"
    assert Settings.model_fields["ALLOW_NON_LOOPBACK_BIND"].default is False

    for invalid in (
        {"EXECUTION_ENGINE": "invalid"},
        {"PERSISTENCE_TIMEOUT_SECONDS": 0.0},
        {"PERSISTENCE_TIMEOUT_SECONDS": -1.0},
        {"PERSISTENCE_TIMEOUT_SECONDS": float("inf")},
        {"PERSISTENCE_TIMEOUT_SECONDS": float("-inf")},
        {"PERSISTENCE_TIMEOUT_SECONDS": float("nan")},
        {"INFERENCE_BREAKER_MAX_FAILURES": 0},
        {"INFERENCE_BREAKER_COOLDOWN_SECONDS": 0.0},
        {"INFERENCE_BREAKER_COOLDOWN_SECONDS": -5.0},
        {"INFERENCE_BREAKER_COOLDOWN_SECONDS": float("inf")},
        {"INFERENCE_BREAKER_COOLDOWN_SECONDS": float("-inf")},
        {"INFERENCE_BREAKER_COOLDOWN_SECONDS": float("nan")},
    ):
        with pytest.raises(ValidationError):
            Settings(**invalid)


@pytest.mark.parametrize(
    "extra_field",
    [
        "api_key",
        "secret",
        "token",
        "password",
        "authorization",
        "headers",
        "strict_deepseek_policy",
        "api_key_env_fallbacks",
    ],
)
def test_inline_secret_and_unknown_fields_rejected_without_leaking(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    extra_field: str,
) -> None:
    secret = "sk-" + "synthetic-inline-extra-value"
    entry = _deepseek_entry()
    entry[extra_field] = secret if extra_field != "strict_deepseek_policy" else True
    path = _write_profiles(tmp_path, _payload(entry, default_profile="deepseek-flash"))
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ProfileConfigError) as exc_info:
        load_profiles(Settings(LLM_PROFILES_PATH=path))
    message = str(exc_info.value)
    assert secret not in message
    assert secret not in caplog.text
    assert "extra_forbidden" in message


def test_pydantic_validation_errors_never_include_input_values(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "sk-" + "synthetic-wrong-type-value"
    entry = _deepseek_entry(max_tokens=secret)
    path = _write_profiles(tmp_path, _payload(entry, default_profile="deepseek-flash"))
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ProfileConfigError) as exc_info:
        load_profiles(Settings(LLM_PROFILES_PATH=path))
    message = str(exc_info.value)
    assert secret not in message
    assert secret not in caplog.text
    assert "max_tokens" in message
    assert "int_type" in message


def test_nested_extra_body_secrets_rejected_without_leaking(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "sk-" + "synthetic-nested-secret"
    bearer_val = "demo-" + "tok"
    lsv2_secret = "lsv2_" + "synthetic-voyage-key"
    caplog.set_level(logging.DEBUG)

    bad_bodies = [
        ({"nested": {"api_key": secret}}, secret),
        ({"auth": "Bearer " + bearer_val}, bearer_val),
        ({"nested": [{"x-api-key": "synthetic-key-value"}]}, "synthetic-key-value"),
        ({"marker": lsv2_secret}, lsv2_secret),
        ({"Nested": {"Authorization": "synthetic-auth-value"}}, "synthetic-auth-value"),
        ({"nested": "prefix BEARER " + "synthetic-bearer-value"}, "synthetic-bearer-value"),
    ]
    for index, (extra_body, forbidden_value) in enumerate(bad_bodies):
        entry = _loopback_entry(
            id=f"local-vllm-{index}",
            extra_body=extra_body,
        )
        path = _write_profiles(
            tmp_path,
            _payload(entry, default_profile=entry["id"]),
        )
        with pytest.raises(ProfileConfigError) as exc_info:
            load_profiles(Settings(LLM_PROFILES_PATH=path))
        message = str(exc_info.value)
        assert forbidden_value not in message
        assert forbidden_value not in caplog.text
        assert "extra_body" in message


@pytest.mark.asyncio
async def test_synthesized_ollama_profile_available_and_registry_adapter() -> None:
    settings = Settings(LLM_PROVIDER="ollama", LLM_MODEL="qwen3:8b")
    loaded = load_profiles(settings)
    assert loaded.default_profile_id == "default"
    assert len(loaded.profiles) == 1
    profile = loaded.profiles[0]
    assert profile.provider == "ollama"
    assert profile.protocol is ProviderProtocol.OLLAMA
    assert profile.api_key_env is None
    assert profile.api_key is None
    assert profile.available is True
    assert profile.strict_deepseek_policy is False
    assert profile.temperature == 0.1
    assert profile.base_url == "http://localhost:11434"
    assert profile.max_tokens == 2000
    assert profile.supports_json_mode is True
    assert profile.extra_body == {}
    assert profile.proxy_url is None
    assert profile.transport_policy == TransportPolicy()

    factory_calls: list[str] = []

    def transport_factory(candidate: ProviderProfileConfig) -> httpx.AsyncBaseTransport:
        factory_calls.append(candidate.profile_id)
        return httpx.MockTransport(lambda request: httpx.Response(500))

    registry = ProviderRegistry(loaded, transport_factory=transport_factory)
    assert registry.default_profile_id == "default"
    assert registry.has_profile("default") is True
    assert registry.has_profile("missing") is False
    summaries = registry.list_profiles()
    assert len(summaries) == 1
    summary = summaries[0]
    assert summary.profile_id == "default"
    assert summary.provider == "ollama"
    assert summary.model == "qwen3:8b"
    assert summary.protocol is ProviderProtocol.OLLAMA
    assert summary.available is True
    assert summary.is_default is True
    assert registry.get_default_summary() == summary
    assert registry.is_default_available() is True
    assert registry.is_any_available() is True
    adapter = registry.get_adapter("default")
    assert isinstance(adapter, OllamaAdapter)
    assert adapter.model_spec == profile.spec
    with pytest.raises(KeyError):
        registry.get_adapter("missing")
    assert factory_calls == ["default"]
    await registry.aclose()


@pytest.mark.asyncio
async def test_loopback_openai_compatible_keyless_profile_available(tmp_path: Path) -> None:
    payload = _payload(
        _loopback_entry(),
        _loopback_entry(
            id="local-locahost",
            base_url="http://localhost:8080/v1",
        ),
        default_profile="local-vllm",
    )
    path = _write_profiles(tmp_path, payload)
    loaded = load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert len(loaded.profiles) == 2
    for profile in loaded.profiles:
        assert profile.protocol is ProviderProtocol.OPENAI_COMPATIBLE
        assert profile.api_key_env is None
        assert profile.api_key is None
        assert profile.available is True
        assert profile.strict_deepseek_policy is False
    registry = ProviderRegistry(loaded)
    for summary in registry.list_profiles():
        adapter = registry.get_adapter(summary.profile_id)
        assert isinstance(adapter, OpenAICompatibleAdapter)
    await registry.aclose()


def test_ollama_protocol_and_provider_consistency(tmp_path: Path) -> None:
    bad_entries = [
        _ollama_entry(api_key_env="OLLAMA_KEY"),
        _ollama_entry(protocol="openai_compatible", api_key_env=None),
        _loopback_entry(protocol="ollama", api_key_env=None),
    ]
    for entry in bad_entries:
        path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
        with pytest.raises(ProfileConfigError):
            load_profiles(Settings(LLM_PROFILES_PATH=path))


def test_base_url_and_proxy_url_security_and_repr_masking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_base_urls = [
        "http://gateway.example/v1",
        "https://user:supersecretpass@gateway.example/v1",
        "https://gateway.example/v1?key=value",
        "https://gateway.example/v1#fragment",
        "ftp://gateway.example/v1",
        "https:///missing-host",
    ]
    for index, base_url in enumerate(bad_base_urls):
        entry = _loopback_entry(id=f"bad-url-{index}", base_url=base_url)
        path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
        with pytest.raises(ProfileConfigError) as exc_info:
            load_profiles(Settings(LLM_PROFILES_PATH=path))
        assert "supersecretpass" not in str(exc_info.value)

    bad_proxies = [
        "http://user:secretproxy@127.0.0.1:8080",
        "socks5://127.0.0.1:1080",
        "ftp://127.0.0.1:21",
    ]
    for index, proxy_url in enumerate(bad_proxies):
        entry = _loopback_entry(id=f"bad-proxy-{index}", proxy_url=proxy_url)
        path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
        with pytest.raises(ProfileConfigError) as exc_info:
            load_profiles(Settings(LLM_PROFILES_PATH=path))
        assert "secretproxy" not in str(exc_info.value)

    secret = "sk-" + "synthetic-repr-secret"
    monkeypatch.setenv("MY_CUSTOM_KEY", secret)
    entry = _loopback_entry(
        id="gateway-profile",
        provider="openrouter",
        base_url="https://gateway.example/v1",
        api_key_env="MY_CUSTOM_KEY",
        extra_body={"metadata_tag": "synthetic-extra-value"},
        proxy_url="http://127.0.0.1:7890",
    )
    path = _write_profiles(tmp_path, _payload(entry, default_profile="gateway-profile"))
    loaded = load_profiles(Settings(LLM_PROFILES_PATH=path))
    profile = loaded.profiles[0]
    assert profile.available is True
    assert profile.api_key is not None
    assert profile.api_key.get_secret_value() == secret
    rendered = repr(profile)
    assert secret not in rendered
    assert "127.0.0.1:7890" not in rendered
    assert "synthetic-extra-value" not in rendered
    assert "[REDACTED]" in rendered


def test_strict_deepseek_policy_and_internal_fallbacks_rejected_in_json(
    tmp_path: Path,
) -> None:
    for field_name, value in (
        ("strict_deepseek_policy", True),
        ("api_key_env_fallbacks", ["LLM_API_KEY"]),
    ):
        entry = _deepseek_entry()
        entry[field_name] = value
        path = _write_profiles(tmp_path, _payload(entry, default_profile="deepseek-flash"))
        with pytest.raises(ProfileConfigError) as exc_info:
            load_profiles(Settings(LLM_PROFILES_PATH=path))
        assert field_name in str(exc_info.value)


@pytest.mark.parametrize(
    "overrides",
    [
        {"supports_json_mode": False},
        {"base_url": "https://api.deepseek.com/v1"},
        {"base_url": "http://127.0.0.1:8000"},
        {"model": "deepseek-chat"},
        {"api_key_env": "LLM_API_KEY"},
        {"max_tokens": 2001},
        {"max_tokens": 0},
        {"protocol": "ollama", "api_key_env": None},
    ],
)
def test_deepseek_canonical_rules_reject_noncanonical_profiles(
    tmp_path: Path, overrides: dict[str, Any]
) -> None:
    entry = _deepseek_entry(**overrides)
    path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
    with pytest.raises(ProfileConfigError):
        load_profiles(Settings(LLM_PROFILES_PATH=path))


def test_deepseek_canonical_profile_available_and_trailing_slash_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "sk-" + "synthetic-deepseek-key"
    monkeypatch.setenv("DEEPSEEK_API_KEY", secret)
    for base_url in ("https://api.deepseek.com", "https://api.deepseek.com/"):
        entry = _deepseek_entry(base_url=base_url)
        path = _write_profiles(tmp_path, _payload(entry, default_profile="deepseek-flash"))
        loaded = load_profiles(Settings(LLM_PROFILES_PATH=path))
        profile = loaded.profiles[0]
        assert profile.strict_deepseek_policy is True
        assert profile.supports_json_mode is True
        assert profile.available is True
        assert profile.api_key is not None
        assert profile.api_key.get_secret_value() == secret
        assert profile.api_key_env == "DEEPSEEK_API_KEY"
        assert profile.api_key_env_fallbacks == ()


def test_reserved_extra_body_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-" + "synthetic-reserved-key")
    reserved_generic = (
        "model",
        "messages",
        "n",
        "max_tokens",
        "temperature",
        "stream",
        "tools",
        "tool_choice",
        "response_format",
    )
    for key in reserved_generic:
        entry = _loopback_entry(extra_body={key: "synthetic-value"})
        path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
        with pytest.raises(ProfileConfigError):
            load_profiles(Settings(LLM_PROFILES_PATH=path))

    entry = _deepseek_entry(extra_body={"thinking": {"type": "disabled"}})
    path = _write_profiles(tmp_path, _payload(entry, default_profile="deepseek-flash"))
    with pytest.raises(ProfileConfigError):
        load_profiles(Settings(LLM_PROFILES_PATH=path))

    # "thinking" is only reserved for DeepSeek profiles.
    entry = _loopback_entry(extra_body={"thinking": {"type": "disabled"}})
    path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
    loaded = load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert loaded.profiles[0].extra_body == {"thinking": {"type": "disabled"}}

    for key, value in (("format", "json"), ("options", {"temperature": 0.0})):
        entry = _ollama_entry(extra_body={key: value})
        path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
        with pytest.raises(ProfileConfigError):
            load_profiles(Settings(LLM_PROFILES_PATH=path))

    entry = _ollama_entry(extra_body={"keep_alive": "5m"})
    path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
    loaded = load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert loaded.profiles[0].extra_body == {"keep_alive": "5m"}


def test_profiles_file_requires_default_profile_when_omitted(tmp_path: Path) -> None:
    entry = _loopback_entry()
    path = _write_profiles(tmp_path, {"profiles": [entry]})
    with pytest.raises(ProfileConfigError) as exc_info:
        load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert "default_profile is required when loading LLM_PROFILES_PATH" in str(
        exc_info.value
    )


def test_profiles_file_requires_default_profile_when_null(tmp_path: Path) -> None:
    entry = _loopback_entry()
    path = _write_profiles(
        tmp_path, {"profiles": [entry], "default_profile": None}
    )
    with pytest.raises(ProfileConfigError) as exc_info:
        load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert "default_profile is required when loading LLM_PROFILES_PATH" in str(
        exc_info.value
    )


def test_settings_default_profile_overrides_omitted_or_null_file_default(
    tmp_path: Path,
) -> None:
    entry = _loopback_entry()
    for payload in (
        {"profiles": [entry]},
        {"profiles": [entry], "default_profile": None},
    ):
        path = _write_profiles(tmp_path, payload)
        loaded = load_profiles(
            Settings(LLM_PROFILES_PATH=path, LLM_DEFAULT_PROFILE="local-vllm")
        )
        assert loaded.default_profile_id == "local-vllm"


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8080/v1\u0000",
        "https://xn--invalid-.example.com/v1",
        "https://example.xn--invalid-.com/v1",
        "https://" + "a" * 64 + ".example.com/v1",
    ],
    ids=[
        "non-printable-ascii",
        "invalid-punycode",
        "noninitial-invalid-punycode",
        "overlong-label",
    ],
)
def test_httpx_incompatible_base_url_rejected_without_leaking(
    tmp_path: Path, url: str
) -> None:
    entry = _loopback_entry(
        id="bad-base-url",
        base_url=url,
        api_key_env="MY_CUSTOM_KEY",
    )
    path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
    with pytest.raises(ProfileConfigError, match="invalid base_url") as exc_info:
        load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert url not in str(exc_info.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8080/v1\u0000",
        "https://xn--invalid-.example.com/v1",
        "https://example.xn--invalid-.com/v1",
        "https://" + "a" * 64 + ".example.com/v1",
    ],
    ids=[
        "non-printable-ascii",
        "invalid-punycode",
        "noninitial-invalid-punycode",
        "overlong-label",
    ],
)
def test_httpx_incompatible_proxy_url_rejected_without_leaking(
    tmp_path: Path, url: str
) -> None:
    entry = _loopback_entry(id="bad-proxy-url", proxy_url=url)
    path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
    with pytest.raises(ProfileConfigError, match="invalid proxy_url") as exc_info:
        load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert url not in str(exc_info.value)


def test_valid_idna2008_punycode_and_ipv6_loopback_urls_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MY_CUSTOM_KEY", "sk-" + "synthetic-idna-key")
    punycode_url = "https://xn--fa-hia.de/v1"
    entry = _loopback_entry(
        id="idna-valid",
        base_url=punycode_url,
        proxy_url=punycode_url,
        api_key_env="MY_CUSTOM_KEY",
    )
    path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
    loaded = load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert loaded.profiles[0].base_url == punycode_url
    assert loaded.profiles[0].proxy_url == punycode_url
    assert loaded.profiles[0].available is True

    ipv6_entry = _loopback_entry(
        id="ipv6-loopback",
        base_url="http://[::1]:8080/v1",
        proxy_url="http://[::1]:8080/v1",
    )
    ipv6_path = _write_profiles(
        tmp_path, _payload(ipv6_entry, default_profile=ipv6_entry["id"])
    )
    ipv6_loaded = load_profiles(Settings(LLM_PROFILES_PATH=ipv6_path))
    assert ipv6_loaded.profiles[0].base_url == "http://[::1]:8080/v1"
    assert ipv6_loaded.profiles[0].proxy_url == "http://[::1]:8080/v1"
    assert ipv6_loaded.profiles[0].available is True


def test_ascii_underscore_service_hostnames_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MY_CUSTOM_KEY", "sk-" + "synthetic-service-key")
    entry = _loopback_entry(
        id="service-alias",
        base_url="https://llm_gateway.internal/v1",
        proxy_url="http://proxy_service:8080",
        api_key_env="MY_CUSTOM_KEY",
    )
    path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
    loaded = load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert loaded.profiles[0].base_url == "https://llm_gateway.internal/v1"
    assert loaded.profiles[0].proxy_url == "http://proxy_service:8080"
    assert loaded.profiles[0].available is True


def test_extra_body_secret_marker_keys_rejected_without_leaking(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    secret_key = "sk-" + "synthetic"
    for index, extra_body in enumerate(
        (
            {secret_key: secret_key},
            {"nested": {secret_key: "synthetic-value"}},
        )
    ):
        caplog.clear()
        caplog.set_level(logging.DEBUG)
        entry = _loopback_entry(
            id=f"secret-key-{index}",
            extra_body=extra_body,
        )
        path = _write_profiles(
            tmp_path,
            _payload(entry, default_profile=entry["id"]),
        )
        with pytest.raises(ProfileConfigError) as exc_info:
            load_profiles(Settings(LLM_PROFILES_PATH=path))
        assert secret_key not in str(exc_info.value)
        assert secret_key not in caplog.text


@pytest.mark.parametrize("token", ["1e400", "-1e400"])
def test_extra_body_non_finite_numbers_rejected_recursively(
    tmp_path: Path, token: str
) -> None:
    sentinel = "__NONFINITE__"
    bodies = [
        {"limit": sentinel},
        {"nested": {"limit": sentinel}},
        {"values": [0, sentinel]},
    ]
    for index, extra_body in enumerate(bodies):
        entry = _loopback_entry(
            id=f"non-finite-{index}",
            extra_body=extra_body,
        )
        raw = json.dumps(_payload(entry, default_profile=entry["id"]))
        raw = raw.replace(f'"{sentinel}"', token)
        path = tmp_path / f"non-finite-{index}.json"
        path.write_text(raw, encoding="utf-8")
        with pytest.raises(ProfileConfigError, match="non-finite number"):
            load_profiles(Settings(LLM_PROFILES_PATH=str(path)))


def test_extra_body_large_finite_integer_allowed(tmp_path: Path) -> None:
    large_int = 10**309
    entry = _loopback_entry(
        id="large-int",
        extra_body={"seed": large_int},
    )
    path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
    loaded = load_profiles(Settings(LLM_PROFILES_PATH=str(path)))
    assert loaded.profiles[0].extra_body["seed"] == large_int


def test_non_ascii_credential_rejected_as_malformed_without_leaking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "synthetic-\u2603"
    monkeypatch.setenv("MY_CUSTOM_KEY", secret)
    entry = _loopback_entry(
        id="gateway-profile",
        provider="openrouter",
        base_url="https://gateway.example/v1",
        api_key_env="MY_CUSTOM_KEY",
    )
    path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
    caplog.set_level(logging.WARNING)
    loaded = load_profiles(Settings(LLM_PROFILES_PATH=path))
    profile = loaded.profiles[0]
    assert profile.available is False
    assert profile.api_key is None
    assert "reason=malformed_secret" in caplog.text
    assert secret not in caplog.text


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:not-a-port",
        "http://localhost:0",
        "http://localhost:65536",
        "http://[::1",
    ],
    ids=["malformed-port", "port-zero", "port-too-large", "malformed-ipv6"],
)
def test_invalid_base_url_port_or_bracket_rejected_without_leaking(
    tmp_path: Path, url: str
) -> None:
    entry = _loopback_entry(id="bad-base-url", base_url=url)
    path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
    with pytest.raises(ProfileConfigError) as exc_info:
        load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert url not in str(exc_info.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:not-a-port",
        "http://localhost:0",
        "http://localhost:65536",
        "http://[::1",
    ],
    ids=["malformed-port", "port-zero", "port-too-large", "malformed-ipv6"],
)
def test_invalid_proxy_url_port_or_bracket_rejected_without_leaking(
    tmp_path: Path, url: str
) -> None:
    entry = _loopback_entry(id="bad-proxy-url", proxy_url=url)
    path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
    with pytest.raises(ProfileConfigError) as exc_info:
        load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert url not in str(exc_info.value)


def test_profile_ids_duplicates_empty_and_default_validation(tmp_path: Path) -> None:
    empty_path = _write_profiles(tmp_path, {"profiles": [], "default_profile": "x"})
    with pytest.raises(ProfileConfigError):
        load_profiles(Settings(LLM_PROFILES_PATH=empty_path))

    duplicate_path = _write_profiles(
        tmp_path,
        _payload(_loopback_entry(), _loopback_entry(), default_profile="local-vllm"),
    )
    with pytest.raises(ProfileConfigError):
        load_profiles(Settings(LLM_PROFILES_PATH=duplicate_path))

    for bad_id in ("", "Uppercase", "-leading", "has space", "dot.id", "a" * 65):
        entry = _loopback_entry(id=bad_id)
        path = _write_profiles(
            tmp_path,
            _payload(entry, default_profile=entry["id"]),
        )
        with pytest.raises(ProfileConfigError):
            load_profiles(Settings(LLM_PROFILES_PATH=path))

    entry = _loopback_entry()
    missing_default = _write_profiles(
        tmp_path, _payload(entry, default_profile="not-present")
    )
    with pytest.raises(ProfileConfigError):
        load_profiles(Settings(LLM_PROFILES_PATH=missing_default))

    second = _loopback_entry(id="second-profile")
    override_payload = _write_profiles(
        tmp_path,
        _payload(entry, second, default_profile="local-vllm"),
    )
    loaded = load_profiles(
        Settings(LLM_PROFILES_PATH=override_payload, LLM_DEFAULT_PROFILE="second-profile")
    )
    assert loaded.default_profile_id == "second-profile"
    summaries = {s.profile_id: s for s in ProviderRegistry(loaded).list_profiles()}
    assert summaries["second-profile"].is_default is True
    assert summaries["local-vllm"].is_default is False

    with pytest.raises(ProfileConfigError):
        load_profiles(
            Settings(
                LLM_PROFILES_PATH=override_payload,
                LLM_DEFAULT_PROFILE="missing-override",
            )
        )


def test_invalid_json_missing_file_and_non_object_root(tmp_path: Path) -> None:
    missing_path = str(tmp_path / "missing-profiles.json")
    with pytest.raises(ProfileConfigError):
        load_profiles(Settings(LLM_PROFILES_PATH=missing_path))

    bad_json_path = tmp_path / "bad.json"
    bad_json_path.write_text('{"profiles": [}', encoding="utf-8")
    with pytest.raises(ProfileConfigError) as exc_info:
        load_profiles(Settings(LLM_PROFILES_PATH=str(bad_json_path)))
    assert "{" not in str(exc_info.value)

    list_root_path = tmp_path / "list-root.json"
    list_root_path.write_text("[]", encoding="utf-8")
    with pytest.raises(ProfileConfigError):
        load_profiles(Settings(LLM_PROFILES_PATH=str(list_root_path)))

    with pytest.raises(ProfileConfigError):
        load_profiles(Settings(LLM_PROFILES_PATH=str(tmp_path)))


def test_llm_base_url_precedence_and_single_profile_synthesis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deepseek_secret = "sk-" + "synthetic-deepseek-synth"
    openai_secret = "sk-" + "synthetic-openai-synth"

    loaded = load_profiles(
        Settings(
            LLM_PROVIDER="deepseek",
            LLM_MODEL="deepseek-flash",
            DEEPSEEK_API_KEY=deepseek_secret,
        )
    )
    profile = loaded.profiles[0]
    assert profile.profile_id == "default"
    assert profile.base_url == "https://api.deepseek.com"
    assert profile.protocol is ProviderProtocol.OPENAI_COMPATIBLE
    assert profile.api_key_env == "DEEPSEEK_API_KEY"
    assert profile.strict_deepseek_policy is True
    assert profile.temperature == 0.0
    assert profile.available is True
    assert profile.api_key is not None
    assert profile.api_key.get_secret_value() == deepseek_secret

    loaded = load_profiles(
        Settings(
            LLM_PROVIDER="openai",
            LLM_MODEL="gpt-4o-mini",
            OPENAI_API_KEY=openai_secret,
        )
    )
    profile = loaded.profiles[0]
    assert profile.base_url == "https://api.openai.com/v1"
    assert profile.api_key_env == "OPENAI_API_KEY"
    assert profile.api_key_env_fallbacks == ("LLM_API_KEY",)
    assert profile.strict_deepseek_policy is False
    assert profile.temperature == 0.0
    assert profile.available is True

    loaded = load_profiles(
        Settings(
            LLM_PROVIDER="openai",
            LLM_MODEL="gpt-4o-mini",
            OPENAI_API_KEY=openai_secret,
            LLM_BASE_URL="http://127.0.0.1:9000/v1",
        )
    )
    assert loaded.profiles[0].base_url == "http://127.0.0.1:9000/v1"

    loaded = load_profiles(
        Settings(
            LLM_PROVIDER="openai",
            LLM_MODEL="gpt-4o-mini",
            OPENAI_API_KEY=openai_secret,
            LLM_BASE_URL="https://gateway.example/v1",
        )
    )
    assert loaded.profiles[0].base_url == "https://gateway.example/v1"

    # Explicit canonical DeepSeek LLM_BASE_URL is honored (trailing slash allowed).
    loaded = load_profiles(
        Settings(
            LLM_PROVIDER="deepseek",
            LLM_MODEL="deepseek-flash",
            DEEPSEEK_API_KEY=deepseek_secret,
            LLM_BASE_URL="https://api.deepseek.com/",
        )
    )
    assert loaded.profiles[0].base_url == "https://api.deepseek.com/"

    # Explicit non-canonical DeepSeek LLM_BASE_URL fails closed.
    with pytest.raises(ProfileConfigError):
        load_profiles(
            Settings(
                LLM_PROVIDER="deepseek",
                LLM_MODEL="deepseek-flash",
                DEEPSEEK_API_KEY=deepseek_secret,
                LLM_BASE_URL="http://localhost:11434",
            )
        )

    # DEEPSEEK_API_BASE takes precedence over LLM_BASE_URL.
    loaded = load_profiles(
        Settings(
            LLM_PROVIDER="deepseek",
            LLM_MODEL="deepseek-flash",
            DEEPSEEK_API_KEY=deepseek_secret,
            DEEPSEEK_API_BASE="https://api.deepseek.com",
            LLM_BASE_URL="http://localhost:11434",
        )
    )
    assert loaded.profiles[0].base_url == "https://api.deepseek.com"

    loaded = load_profiles(
        Settings(
            LLM_PROVIDER="ollama",
            LLM_MODEL="qwen3:8b",
            LLM_BASE_URL="http://127.0.0.1:11435",
        )
    )
    assert loaded.profiles[0].base_url == "http://127.0.0.1:11435"

    loaded = load_profiles(
        Settings(
            LLM_PROVIDER="ollama",
            LLM_MODEL="qwen3:8b",
            LLM_DEFAULT_PROFILE="custom-ollama",
        )
    )
    assert loaded.default_profile_id == "custom-ollama"
    assert loaded.profiles[0].profile_id == "custom-ollama"

    with pytest.raises(ProfileConfigError):
        load_profiles(
            Settings(
                LLM_PROVIDER="ollama",
                LLM_MODEL="qwen3:8b",
                LLM_DEFAULT_PROFILE="Bad Name",
            )
        )

    # Unused tmp_path keeps tmp_path fixture usage explicit for parity.
    assert tmp_path.is_dir()


def test_openai_llm_api_key_fallback_and_deepseek_no_fallback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    fallback_secret = "sk-" + "synthetic-llm-api-key"
    primary_secret = "sk-" + "synthetic-openai-primary"

    loaded = load_profiles(
        Settings(
            LLM_PROVIDER="openai",
            LLM_MODEL="gpt-4o-mini",
            LLM_API_KEY=fallback_secret,
        )
    )
    profile = loaded.profiles[0]
    assert profile.available is True
    assert profile.api_key is not None
    assert profile.api_key.get_secret_value() == fallback_secret

    loaded = load_profiles(
        Settings(
            LLM_PROVIDER="openai",
            LLM_MODEL="gpt-4o-mini",
            OPENAI_API_KEY=primary_secret,
            LLM_API_KEY=fallback_secret,
        )
    )
    assert loaded.profiles[0].api_key is not None
    assert loaded.profiles[0].api_key.get_secret_value() == primary_secret

    caplog.set_level(logging.WARNING)
    leaked_marker = "synthetic-deepseek-llm-fallback"
    loaded = load_profiles(
        Settings(
            LLM_PROVIDER="deepseek",
            LLM_MODEL="deepseek-flash",
            LLM_API_KEY="sk-" + leaked_marker,
        )
    )
    profile = loaded.profiles[0]
    assert profile.available is False
    assert profile.api_key is None
    assert (
        "event=profile_unavailable profile_id=default provider=deepseek "
        "reason=missing_secret"
    ) in caplog.text
    assert leaked_marker not in caplog.text

    caplog.clear()
    malformed_secret = "wrong-prefix-" + "synthetic-malformed-value"
    monkeypatch.setenv("DEEPSEEK_API_KEY", malformed_secret)
    loaded = load_profiles(
        Settings(
            LLM_PROVIDER="deepseek",
            LLM_MODEL="deepseek-flash",
        )
    )
    profile = loaded.profiles[0]
    assert profile.available is False
    assert profile.api_key is None
    assert "reason=malformed_secret" in caplog.text
    assert malformed_secret not in caplog.text


def test_arbitrary_api_key_env_from_dotenv_and_disable_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "sk-" + "synthetic-dotenv-arbitrary"
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        f"MY_CUSTOM_KEY={secret}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HEMDOV_DISABLE_DOTENV", "0")

    entries = [
        _loopback_entry(
            id=f"gateway-{index}",
            provider="openrouter",
            base_url="https://gateway.example/v1",
            api_key_env="MY_CUSTOM_KEY",
        )
        for index in range(2)
    ]
    path = _write_profiles(
        tmp_path,
        _payload(*entries, default_profile="gateway-0"),
    )

    real_dotenv_values = profile_loader_module.dotenv_values
    calls: list[Path] = []

    def counting_dotenv_values(path_arg: Any) -> Any:
        calls.append(Path(path_arg))
        return real_dotenv_values(path_arg)

    monkeypatch.setattr(
        profile_loader_module, "dotenv_values", counting_dotenv_values
    )
    env_before = dict(os.environ)
    loaded = load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert len(loaded.profiles) == 2
    for profile in loaded.profiles:
        assert profile.available is True
        assert profile.api_key is not None
        assert profile.api_key.get_secret_value() == secret
    assert len(calls) == 1
    assert dict(os.environ) == env_before
    assert "MY_CUSTOM_KEY" not in os.environ

    # Repeated calls are idempotent.
    loaded_again = load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert [p.available for p in loaded_again.profiles] == [True, True]

    # HEMDOV_DISABLE_DOTENV=1 guarantees `.env` is never opened.
    monkeypatch.setenv("HEMDOV_DISABLE_DOTENV", "1")
    calls.clear()

    def forbidden_dotenv_values(path_arg: Any) -> Any:
        raise AssertionError("dotenv_values must not be called when dotenv is disabled")

    monkeypatch.setattr(
        profile_loader_module, "dotenv_values", forbidden_dotenv_values
    )
    caplog.set_level(logging.WARNING)
    loaded_disabled = load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert all(profile.available is False for profile in loaded_disabled.profiles)
    assert all(profile.api_key is None for profile in loaded_disabled.profiles)
    assert "reason=missing_secret" in caplog.text
    assert secret not in caplog.text


def test_unreadable_dotenv_logs_warning_and_treats_snapshot_as_empty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("MY_CUSTOM_KEY=synthetic\n", encoding="utf-8")
    monkeypatch.setenv("HEMDOV_DISABLE_DOTENV", "0")

    def unreadable_dotenv_values(path_arg: Any) -> Any:
        raise OSError("synthetic unreadable dotenv")

    monkeypatch.setattr(
        profile_loader_module, "dotenv_values", unreadable_dotenv_values
    )
    entry = _loopback_entry(
        provider="openrouter",
        base_url="https://gateway.example/v1",
        api_key_env="MY_CUSTOM_KEY",
    )
    path = _write_profiles(tmp_path, _payload(entry, default_profile="local-vllm"))
    caplog.set_level(logging.WARNING)
    loaded = load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert loaded.profiles[0].available is False
    assert "event=dotenv_snapshot_unreadable" in caplog.text
    assert "reason=missing_secret" in caplog.text


@pytest.mark.asyncio
async def test_missing_secret_unavailable_registry_retains_metadata_and_skips_adapter(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    missing_entry = _loopback_entry(
        id="missing-key",
        provider="openrouter",
        base_url="https://gateway.example/v1",
        api_key_env="MY_CUSTOM_KEY",
    )
    ready_entry = _loopback_entry(id="ready-local")
    path = _write_profiles(
        tmp_path,
        _payload(missing_entry, ready_entry, default_profile="missing-key"),
    )
    caplog.set_level(logging.WARNING)
    loaded = load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert len(loaded.profiles) == 2
    assert loaded.profiles[0].available is False
    assert loaded.profiles[0].api_key is None
    assert loaded.profiles[1].available is True
    assert (
        "event=profile_unavailable profile_id=missing-key provider=openrouter "
        "reason=missing_secret"
    ) in caplog.text

    factory_ids: list[str] = []

    def transport_factory(candidate: ProviderProfileConfig) -> httpx.AsyncBaseTransport:
        factory_ids.append(candidate.profile_id)
        return httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {"content": "synthetic"},
                            "finish_reason": "stop",
                        }
                    ]
                },
            )
        )

    registry = ProviderRegistry(loaded, transport_factory=transport_factory)
    summary_by_id = {item.profile_id: item for item in registry.list_profiles()}
    assert summary_by_id["missing-key"].available is False
    assert summary_by_id["missing-key"].is_default is True
    assert summary_by_id["ready-local"].available is True
    assert registry.get_default_summary() == summary_by_id["missing-key"]
    assert registry.is_default_available() is False
    assert registry.is_any_available() is True
    assert registry.has_profile("missing-key") is True
    assert registry.get_adapter("missing-key") is None
    assert isinstance(registry.get_adapter("ready-local"), OpenAICompatibleAdapter)
    with pytest.raises(KeyError):
        registry.get_adapter("does-not-exist")
    assert factory_ids == ["ready-local"]
    await registry.aclose()


def test_native_providers_without_profiles_path_raise_and_gateway_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for provider in ("anthropic", "gemini"):
        with pytest.raises(ProfileConfigError) as exc_info:
            load_profiles(
                Settings(
                    LLM_PROVIDER=provider,
                    LLM_MODEL="synthetic-model",
                )
            )
        message = str(exc_info.value)
        assert "LLM_PROFILES_PATH" in message
        assert "EXECUTION_ENGINE=dspy" in message

    with pytest.raises(ProfileConfigError):
        load_profiles(
            Settings(LLM_PROVIDER="some-unknown-provider", LLM_MODEL="synthetic-model")
        )

    monkeypatch.setenv("MY_CUSTOM_KEY", "sk-" + "synthetic-gateway-key")
    entry = _loopback_entry(
        id="anthropic-gateway",
        provider="anthropic",
        base_url="https://gateway.example/v1",
        api_key_env="MY_CUSTOM_KEY",
    )
    path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
    loaded = load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert loaded.profiles[0].available is True
    assert loaded.profiles[0].provider == "anthropic"
    assert loaded.profiles[0].protocol is ProviderProtocol.OPENAI_COMPATIBLE


def test_transport_policy_enforces_single_shot_invariants() -> None:
    policy = TransportPolicy()
    assert policy.max_retries == 0
    assert policy.follow_redirects is False
    assert policy.trust_env is False
    for kwargs in (
        {"max_retries": 1},
        {"follow_redirects": True},
        {"trust_env": True},
    ):
        with pytest.raises(ValueError):
            TransportPolicy(**kwargs)


def test_loaded_profiles_and_provider_profile_are_frozen(tmp_path: Path) -> None:
    from dataclasses import FrozenInstanceError

    entry = _loopback_entry()
    path = _write_profiles(tmp_path, _payload(entry, default_profile=entry["id"]))
    loaded = load_profiles(Settings(LLM_PROFILES_PATH=path))
    assert isinstance(loaded, LoadedProfiles)
    profile = loaded.profiles[0]
    assert isinstance(profile, ProviderProfileConfig)
    with pytest.raises(FrozenInstanceError):
        profile.available = False  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        loaded.default_profile_id = None  # type: ignore[misc]


def test_pathological_json_raises_profile_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    oversized_path = tmp_path / "oversized.json"
    oversized_path.write_text(
        '{"default_profile":"a","profiles":[{"max_tokens":' + "9" * 5000 + "}]}",
        encoding="utf-8",
    )
    with pytest.raises(ProfileConfigError, match=r"^Invalid JSON in LLM profiles file$"):
        load_profiles(Settings(LLM_PROFILES_PATH=str(oversized_path)))

    valid_path = tmp_path / "nested.json"
    valid_path.write_text("{}", encoding="utf-8")

    def _raise_recursion(_raw: str) -> object:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(json, "loads", _raise_recursion)
    with pytest.raises(ProfileConfigError, match=r"^Invalid JSON in LLM profiles file$"):
        load_profiles(Settings(LLM_PROFILES_PATH=str(valid_path)))
