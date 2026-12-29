"""Differential tests for json_repair 0.60.1 through DSPy adapter paths.

All tests are offline and never read a ``.env`` file.
"""

from __future__ import annotations

import os
from typing import Any, cast

os.environ.setdefault("HEMDOV_DISABLE_DOTENV", "1")
os.environ.setdefault("PYTHON_DOTENV_DISABLED", "1")
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("LITELLM_TELEMETRY", "False")

import dspy
import json_repair
import pytest
from dspy.adapters.chat_adapter import ChatAdapter
from dspy.adapters.json_adapter import JSONAdapter
from dspy.adapters.utils import parse_value
from dspy.utils.exceptions import AdapterParseError
from pydantic import BaseModel


class NestedItem(BaseModel):
    """Nested Pydantic model used for typed-field coverage."""

    name: str
    score: int


class AnswerOnly(dspy.Signature):  # type: ignore[misc]
    """Minimal signature with one string output."""

    answer: str = dspy.OutputField()


class TypedOutputs(dspy.Signature):  # type: ignore[misc]
    """Signature exercising every required output annotation."""

    count: int = dspy.OutputField()
    ratio: float = dspy.OutputField()
    enabled: bool = dspy.OutputField()
    tags: list[str] = dspy.OutputField()
    item: NestedItem = dspy.OutputField()
    metadata: dict[str, Any] = dspy.OutputField()


class ToolCallOutput(dspy.Signature):  # type: ignore[misc]
    """Signature with a ToolCalls output field."""

    tool_calls: dspy.ToolCalls = dspy.OutputField()


@pytest.fixture
def adapter() -> JSONAdapter:
    """Return a JSONAdapter with native function calling disabled."""
    return JSONAdapter(use_native_function_calling=False)


@pytest.fixture(params=["chat", "json"])
def tool_adapter(request: pytest.FixtureRequest) -> Any:
    """Return ChatAdapter and JSONAdapter instances for tool-call paths."""
    mode = cast(str, request.param)
    if mode == "json":
        return JSONAdapter(use_native_function_calling=True)
    return ChatAdapter(use_native_function_calling=True)


def parse_dict(
    adapter: JSONAdapter,
    signature: type[Any],
    completion: str,
) -> dict[str, Any]:
    """Parse completion and assert the adapter returned a dictionary."""
    result = adapter.parse(signature, completion)
    assert isinstance(result, dict)
    return cast(dict[str, Any], result)


# ---------------------------------------------------------------------------
# 1. Malformed JSON through json_repair.loads and JSONAdapter.parse
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("completion", "expected_repair"),
    [
        ('{"answer": "trailing",}', {"answer": "trailing"}),
        ("{'answer': 'single'}", {"answer": "single"}),
        ("{answer: 'unquoted'}", {"answer": "unquoted"}),
        ('{"answer": "missing-brace"', {"answer": "missing-brace"}),
    ],
)
def test_malformed_json_repair_and_adapter_parse(
    adapter: JSONAdapter,
    completion: str,
    expected_repair: dict[str, Any],
) -> None:
    """Malformed JSON is repaired identically by json_repair and JSONAdapter."""
    repaired = json_repair.loads(completion)
    assert isinstance(repaired, dict)
    assert repaired == expected_repair
    assert parse_dict(adapter, AnswerOnly, completion) == {
        "answer": expected_repair["answer"]
    }


def test_malformed_json_unquoted_keys_repair() -> None:
    """Unquoted keys repair into a dictionary with deterministic values."""
    repaired = json_repair.loads("{answer: 'unquoted', extra: 2}")
    assert isinstance(repaired, dict)
    assert repaired == {"answer": "unquoted", "extra": 2}


def test_malformed_json_missing_closing_brace_repair() -> None:
    """A missing closing brace is repaired without losing field values."""
    repaired = json_repair.loads('{"answer": "no-close"')
    assert isinstance(repaired, dict)
    assert repaired == {"answer": "no-close"}


# ---------------------------------------------------------------------------
# 2. Markdown-fenced JSON with surrounding prose through JSONAdapter.parse
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "completion",
    [
        (
            "Sure, here is the result:\n"
            "```json\n"
            '{"answer": "fenced"}\n'
            "```\n"
            "Let me know if you need anything else."
        ),
        (
            "Leading prose\n"
            "```\n"
            '{"answer": "fenced"}\n'
            "```\n"
            "Trailing prose"
        ),
    ],
)
def test_markdown_fenced_json_parsed_by_adapter(
    adapter: JSONAdapter,
    completion: str,
) -> None:
    """JSONAdapter extracts and parses fenced JSON surrounded by prose."""
    assert parse_dict(adapter, AnswerOnly, completion) == {"answer": "fenced"}


# ---------------------------------------------------------------------------
# 3. Multiple top-level JSON objects: deterministic shape and non-dict guard
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "completion",
    [
        '{"answer": "first"} {"other": "second"}',
        '{"answer": "first"}\n{"other": "second"}',
        '{"answer": "first"}, {"other": "second"}',
    ],
)
def test_multiple_top_level_objects_deterministic_list_shape(
    completion: str,
) -> None:
    """json_repair 0.60.1 returns an ordered list for distinct-key objects."""
    expected: list[dict[str, Any]] = [
        {"answer": "first"},
        {"other": "second"},
    ]
    for _ in range(5):
        repaired = json_repair.loads(completion)
        assert isinstance(repaired, list)
        assert repaired == expected


def test_multiple_top_level_objects_duplicate_keys_merge_deterministically() -> None:
    """Duplicate top-level keys merge to a dict with the last value winning."""
    completion = '{"answer": "first"} {"answer": "second"}'
    for _ in range(5):
        repaired = json_repair.loads(completion)
        assert isinstance(repaired, dict)
        assert repaired == {"answer": "second"}


def test_multiple_top_level_objects_adapter_extracts_first_object(
    adapter: JSONAdapter,
) -> None:
    """JSONAdapter's brace regex extracts the first object without merging values."""
    completion = '{"answer": "first"} {"answer": "second"}'
    assert json_repair.loads(completion) == {"answer": "second"}
    parsed = parse_dict(adapter, AnswerOnly, completion)
    assert parsed == {"answer": "first"}
    assert parsed != {"answer": "second"}


@pytest.mark.parametrize(
    "completion",
    [
        "[1, 2, 3]",
        '"just a string"',
        "42",
        "prose without any JSON object",
        "[1, 2] [3, 4]",
    ],
)
def test_adapter_rejects_non_dict_repair_results(
    adapter: JSONAdapter,
    completion: str,
) -> None:
    """JSONAdapter raises AdapterParseError when json_repair yields a non-dict."""
    with pytest.raises(AdapterParseError) as exc_info:
        adapter.parse(AnswerOnly, completion)
    assert "cannot be serialized to a JSON object" in str(exc_info.value)


# ---------------------------------------------------------------------------
# 4. Typed fields through parse_value and JSONAdapter.parse
# ---------------------------------------------------------------------------


def test_parse_value_handles_all_required_annotations() -> None:
    """parse_value converts repaired JSON strings into the declared types."""
    count = parse_value("3", int)
    ratio = parse_value("0.75", float)
    enabled = parse_value("true", bool)
    tags = parse_value('["alpha", "beta"]', list[str])
    item = parse_value("{'name': 'widget', 'score': 5}", NestedItem)
    metadata = parse_value('{"source": "unit-test", "nested": {"k": 1}}', dict[str, Any])

    assert count == 3
    assert isinstance(count, int)
    assert ratio == 0.75
    assert isinstance(ratio, float)
    assert enabled is True
    assert tags == ["alpha", "beta"]
    assert item == NestedItem(name="widget", score=5)
    assert isinstance(item, NestedItem)
    assert metadata == {"source": "unit-test", "nested": {"k": 1}}
    assert isinstance(metadata, dict)


def test_adapter_parse_typed_fields(adapter: JSONAdapter) -> None:
    """JSONAdapter.parse casts every typed field after json_repair parsing."""
    completion = (
        "{"
        '"count": 3, '
        '"ratio": 0.75, '
        '"enabled": true, '
        '"tags": ["alpha", "beta"], '
        '"item": {"name": "widget", "score": 5}, '
        '"metadata": {"source": "unit-test", "nested": {"k": 1}}'
        "}"
    )
    parsed = parse_dict(adapter, TypedOutputs, completion)

    assert parsed["count"] == 3
    assert isinstance(parsed["count"], int)
    assert parsed["ratio"] == 0.75
    assert isinstance(parsed["ratio"], float)
    assert parsed["enabled"] is True
    assert parsed["tags"] == ["alpha", "beta"]
    assert parsed["item"] == NestedItem(name="widget", score=5)
    assert isinstance(parsed["item"], NestedItem)
    assert parsed["metadata"] == {"source": "unit-test", "nested": {"k": 1}}
    assert isinstance(parsed["metadata"], dict)


def test_adapter_parse_malformed_typed_fields(adapter: JSONAdapter) -> None:
    """Malformed typed JSON is repaired before type casting."""
    completion = (
        "{'count': 4, 'ratio': 1.25, 'enabled': false, "
        "'tags': ['gamma'], 'item': {'name': 'gadget', 'score': 9}, "
        "'metadata': {'source': 'malformed'},}"
    )
    parsed = parse_dict(adapter, TypedOutputs, completion)

    assert parsed["count"] == 4
    assert parsed["ratio"] == 1.25
    assert parsed["enabled"] is False
    assert parsed["tags"] == ["gamma"]
    assert parsed["item"] == NestedItem(name="gadget", score=9)
    assert parsed["metadata"] == {"source": "malformed"}


# ---------------------------------------------------------------------------
# 5. Tool-call JSON arguments through DSPy's tool-call parsing path
# ---------------------------------------------------------------------------


def test_tool_call_arguments_repaired_and_fenced(
    tool_adapter: Any,
) -> None:
    """Native tool-call arguments are repaired through json_repair.loads."""
    outputs: list[dict[str, Any]] = [
        {
            "text": "",
            "tool_calls": [
                {
                    "function": {
                        "name": "search",
                        "arguments": '{"query": "pytest", "limit": 5,}',
                    }
                },
                {
                    "function": {
                        "name": "fenced_tool",
                        "arguments": '```json\n{"query": "fenced", "limit": 2}\n```',
                    }
                },
                {
                    "function": {
                        "name": "unquoted_tool",
                        "arguments": "{query: 'unquoted', limit: 3}",
                    }
                },
            ],
        }
    ]
    results = cast(
        list[dict[str, Any]],
        tool_adapter._call_postprocess(
            ToolCallOutput,
            ToolCallOutput,
            outputs,
            object(),
        ),
    )

    tool_calls = results[0]["tool_calls"]
    calls = cast(list[Any], tool_calls.tool_calls)
    assert [call.name for call in calls] == [
        "search",
        "fenced_tool",
        "unquoted_tool",
    ]
    assert [call.args for call in calls] == [
        {"query": "pytest", "limit": 5},
        {"query": "fenced", "limit": 2},
        {"query": "unquoted", "limit": 3},
    ]


def test_tool_call_arguments_direct_json_repair() -> None:
    """Malformed and fenced tool arguments repair to argument dictionaries."""
    malformed = json_repair.loads('{"query": "pytest", "limit": 5,}')
    fenced = json_repair.loads('```json\n{"query": "fenced", "limit": 2}\n```')
    unquoted = json_repair.loads("{query: 'unquoted', limit: 3}")

    assert isinstance(malformed, dict)
    assert malformed == {"query": "pytest", "limit": 5}
    assert isinstance(fenced, dict)
    assert fenced == {"query": "fenced", "limit": 2}
    assert isinstance(unquoted, dict)
    assert unquoted == {"query": "unquoted", "limit": 3}


def test_adapter_parse_tool_calls_from_text(adapter: JSONAdapter) -> None:
    """JSONAdapter.parse validates ToolCalls produced by json_repair."""
    completion = (
        '{"tool_calls": ['
        '{"name": "search", "args": {"query": "hello"}},'
        '{"name": "translate", "args": {"text": "world"}}'
        "]}"
    )
    parsed = parse_dict(adapter, ToolCallOutput, completion)
    tool_calls = parsed["tool_calls"]
    calls = cast(list[Any], tool_calls.tool_calls)
    assert [call.name for call in calls] == ["search", "translate"]
    assert [call.args for call in calls] == [
        {"query": "hello"},
        {"text": "world"},
    ]
