"""Unit tests for fail-closed pricing rate resolution."""

from __future__ import annotations

import pytest

from hemdov.infrastructure.pricing import PRICING_TABLE, resolve_rates


def test_pricing_table_is_documented_as_usd_per_thousand_tokens():
    import hemdov.infrastructure.pricing as pricing_module

    assert "USD per 1,000 tokens" in pricing_module.__doc__
    assert pricing_module.__all__ == ["PRICING_TABLE", "resolve_rates"]


@pytest.mark.parametrize(
    "provider,model",
    [
        ("deepseek", "deepseek-flash"),
        ("deepseek", "deepseek-chat"),
        ("deepseek", "deepseek-reasoner"),
        ("deepseek", "deepseek-v4-pro"),
        ("openai", "gpt-4o-mini"),
        ("openai", "gpt-4o"),
        ("anthropic", "claude-haiku-4-5-20251001"),
        ("anthropic", "claude-sonnet-4-5-20250929"),
        ("anthropic", "claude-opus-4-20250514"),
        ("gemini", "gemini-2.0-flash-exp"),
        ("gemini", "gemini-2.5-pro"),
    ],
)
def test_known_provider_model_returns_expected_rates(provider, model):
    rates = resolve_rates(provider, model)

    assert rates == PRICING_TABLE[provider][model]
    assert rates is not PRICING_TABLE[provider][model]


def test_returned_rates_are_fresh_copies_and_mutation_does_not_alter_table():
    snapshot = {
        provider: {
            model: dict(rates)
            for model, rates in models.items()
        }
        for provider, models in PRICING_TABLE.items()
    }

    first = resolve_rates("deepseek", "deepseek-flash")
    assert first is not None
    first["input"] = 999.0
    first["extra"] = 1.0

    second = resolve_rates("deepseek", "deepseek-flash")
    assert second == snapshot["deepseek"]["deepseek-flash"]
    assert resolve_rates("deepseek", "deepseek-flash") is not first
    assert PRICING_TABLE == snapshot


@pytest.mark.parametrize(
    "provider,model",
    [
        (" DeepSeek ", "deepseek-flash"),
        ("DEEPSEEK", " deepseek-chat "),
        ("OpenAI", "gpt-4o-mini"),
        ("ANTHROPIC", "claude-sonnet-4-5-20250929"),
        ("Gemini", "gemini-2.5-pro"),
    ],
)
def test_provider_case_and_surrounding_whitespace_are_normalized(provider, model):
    assert resolve_rates(provider, model) == PRICING_TABLE[
        provider.strip().lower()
    ][model.strip()]


def test_model_ids_are_matched_exactly_and_whitespace_trimmed():
    assert resolve_rates("deepseek", "  deepseek-chat  ") == PRICING_TABLE[
        "deepseek"
    ]["deepseek-chat"]
    # Exact pair matching: model IDs are not case-folded.
    assert resolve_rates("deepseek", "DeepSeek-Chat") is None


@pytest.mark.parametrize("model", ["llama3:latest", "qwen3-coder:30b", "any/model"])
def test_ollama_arbitrary_non_empty_model_falls_back_to_default(model):
    rates = resolve_rates("ollama", model)

    assert rates == {"input": 0.0, "output": 0.0}
    assert rates == PRICING_TABLE["ollama"]["default"]
    assert rates is not PRICING_TABLE["ollama"]["default"]

    mutated = resolve_rates("ollama", model)
    mutate = dict(mutated)
    mutate["input"] = 999.0
    assert PRICING_TABLE["ollama"]["default"]["input"] == 0.0


def test_ollama_case_and_whitespace_normalized_fallback():
    assert resolve_rates(" OLLAMA ", "  llama3  ") == {
        "input": 0.0,
        "output": 0.0,
    }


@pytest.mark.parametrize("model", ["", "   ", "\n\t"])
def test_ollama_blank_or_whitespace_model_returns_none(model):
    assert resolve_rates("ollama", model) is None


@pytest.mark.parametrize(
    "provider,model",
    [
        ("openai", "unknown-model"),
        ("deepseek", "unknown-model"),
        ("anthropic", "gpt-4o"),
        ("gemini", "gemini-unknown"),
        ("unknown-provider", "deepseek-flash"),
        ("deepseek", "deepseek/deepseek-flash"),
        ("openrouter", "deepseek/deepseek-flash"),
        ("", "deepseek-flash"),
        ("deepseek", ""),
    ],
)
def test_unknown_provider_or_model_fails_closed_with_none(provider, model):
    assert resolve_rates(provider, model) is None


def test_litellm_prefixed_id_does_not_match_cloud_model():
    assert resolve_rates("deepseek", "deepseek/deepseek-flash") is None
    assert resolve_rates("deepseek/deepseek", "deepseek-flash") is None
