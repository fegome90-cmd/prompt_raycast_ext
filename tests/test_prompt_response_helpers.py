"""Unit tests for pure prompt response helpers."""

import uuid

import pytest

from hemdov.domain.services.prompt_response_helpers import (
    TRUNCATION_THRESHOLD_RATIO,
    classify_intent,
    generate_stable_prompt_id,
    normalize_framework,
    truncate_improved_prompt,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("chain-of-thought", "chain-of-thought"),
        ("tree-of-thoughts", "tree-of-thoughts"),
        ("decomposition", "decomposition"),
        ("role-playing", "role-playing"),
        ("general", "general"),
        ("  CHAIN-OF-THOUGHT  ", "chain-of-thought"),
        ("Decomposition: break down into steps", "decomposition"),
        ("chain reasoning", "chain-of-thought"),
        ("CoT with examples", "chain-of-thought"),
        ("Tree search plan", "tree-of-thoughts"),
        ("ToT beam strategy", "tree-of-thoughts"),
        ("role based orchestration", "role-playing"),
        ("general purpose", "general"),
    ],
)
def test_normalize_framework_known_and_heuristic(raw: str, expected: str):
    assert normalize_framework(raw) == (expected, False)


@pytest.mark.parametrize("raw", ["", "   ", "unrecognized", "maybe something else"])
def test_normalize_framework_unknown_falls_back(raw: str):
    assert normalize_framework(raw) == ("decomposition", True)


@pytest.mark.parametrize(
    ("idea", "context", "expected"),
    [
        ("Fix a bug in the cache", "", "DEBUG"),
        ("Refactor and fix the bug", "", "DEBUG"),
        ("Refactor this module", "", "REFACTOR"),
        ("Clean up and explain how it works", "", "REFACTOR"),
        ("Explain this code", "", "EXPLAIN"),
        ("How does it work?", "", "EXPLAIN"),
        ("Describe the design", "", "EXPLAIN"),
        ("What is a monad?", "", "EXPLAIN"),
        ("Write a new function", "", "GENERATE"),
        ("Design a prompt", "debug the failure", "DEBUG"),
        ("Design a prompt", "explain the intent", "EXPLAIN"),
    ],
)
def test_classify_intent_priorities(idea: str, context: str, expected: str):
    assert classify_intent(idea, context) == expected


def test_generate_stable_prompt_id_is_deterministic_uuid():
    first = generate_stable_prompt_id("idea", "context", "legacy")
    second = generate_stable_prompt_id("idea", "context", "legacy")

    assert first == second
    assert str(uuid.UUID(first)) == first
    assert generate_stable_prompt_id("idea", "context", "nlac") != first
    assert generate_stable_prompt_id("other", "context", "legacy") != first


def test_truncation_threshold_ratio_constant():
    assert TRUNCATION_THRESHOLD_RATIO == 0.7


def test_truncate_returns_text_unchanged_when_within_limit():
    text = "a" * 10
    assert truncate_improved_prompt(text, 10, add_suffix=True) == text
    assert truncate_improved_prompt(text, 20, add_suffix=False) == text


def test_truncate_prefers_period_after_threshold():
    text = "a" * 700 + "." + "b" * 200
    result = truncate_improved_prompt(text, 800, add_suffix=True)
    assert result == "a" * 700 + "."
    assert len(result) == 701


def test_truncate_prefers_period_over_newline_after_threshold():
    text = "a" * 700 + "\n" + "b" * 49 + "." + "c" * 200
    result = truncate_improved_prompt(text, 800, add_suffix=True)
    assert result == "a" * 700 + "\n" + "b" * 49 + "."
    assert len(result) == 751


def test_truncate_uses_newline_when_period_not_after_threshold():
    text = "a" * 100 + "." + "b" * 599 + "\n" + "c" * 300
    result = truncate_improved_prompt(text, 800, add_suffix=True)
    assert result == "a" * 100 + "." + "b" * 599
    assert len(result) == 700


def test_truncate_ignores_boundary_markers_at_or_before_threshold():
    threshold = int(800 * 0.7)
    text = "a" * threshold + "." + "b" * 900
    result = truncate_improved_prompt(text, 800, add_suffix=True)
    assert result == "a" * threshold + "." + "b" * (800 - threshold - 1) + "..."
    assert len(result) == 803


def test_truncate_hard_cut_adds_suffix_for_simple_max_803():
    text = "x" * 1200
    result = truncate_improved_prompt(text, 800, add_suffix=True)
    assert result == "x" * 800 + "..."
    assert len(result) == 803


def test_truncate_hard_cut_without_suffix_respects_2000_bound():
    text = "x" * 2500
    result = truncate_improved_prompt(text, 2000, add_suffix=False)
    assert result == "x" * 2000
    assert len(result) == 2000
