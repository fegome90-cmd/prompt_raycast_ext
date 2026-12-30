"""Unit tests for PromptArtifact JSON validation and helpers."""

import json

import pytest

from hemdov.domain.entities.prompt_artifact import (
    PromptArtifact,
    PromptArtifactParseResult,
    dspy_prediction_to_artifact,
)
from hemdov.domain.errors import LLMIncompleteResponseError

_MISSING = object()


def _payload(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "improved_prompt": "  Act as an architect. Design a cache.  ",
        "role": "  Architect  ",
        "directive": "  Design a cache  ",
        "framework": "  decomposition  ",
        "guardrails": ["  be concise  ", "", "   ", "stay factual"],
        "reasoning": "  improved structure  ",
        "confidence": " 0.85 ",
    }
    data.update(overrides)
    return data


def _parse(data: object) -> PromptArtifactParseResult:
    return PromptArtifact.from_json_text(json.dumps(data))


def _assert_incomplete(raw_text: object) -> None:
    with pytest.raises(LLMIncompleteResponseError) as exc_info:
        PromptArtifact.from_json_text(raw_text)  # type: ignore[arg-type]
    exc = exc_info.value
    assert exc.http_status == 502
    assert exc.error_code == "llm_incomplete_response"
    assert str(exc) == "LLM provider returned an incomplete response."


def test_valid_json_is_parsed_and_normalized():
    result = _parse(_payload())

    artifact = result.artifact
    assert artifact.improved_prompt == "Act as an architect. Design a cache."
    assert artifact.role == "Architect"
    assert artifact.directive == "Design a cache"
    assert artifact.framework == "decomposition"
    assert artifact.guardrails == ("be concise", "stay factual")
    assert artifact.reasoning == "improved structure"
    assert artifact.confidence == 0.85
    assert result.framework_raw == "decomposition"
    assert result.framework_fallback_used is False


def test_extra_keys_are_ignored():
    result = _parse(_payload(unexpected="ignored", nested={"x": 1}))
    assert result.artifact.role == "Architect"
    assert result.artifact.framework == "decomposition"


def test_fenced_or_prose_json_is_rejected():
    raw = json.dumps(_payload())
    _assert_incomplete(f"```json\n{raw}\n```")
    _assert_incomplete(f"Here is the prompt:\n{raw}")
    _assert_incomplete(f"{raw}\nThanks")


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "not json",
        "[]",
        "[1, 2, 3]",
        "null",
        "42",
        '"just a string"',
    ],
)
def test_non_json_or_non_object_roots_are_rejected(raw):
    _assert_incomplete(raw)


@pytest.mark.parametrize(
    "raw",
    [
        '{"improved_prompt": ' + "9" * 5000 + "}",
        "[" * 2000 + "]" * 2000,
    ],
    ids=["huge-integer", "deep-nesting"],
)
def test_json_value_and_recursion_errors_are_translated(raw):
    _assert_incomplete(raw)


@pytest.mark.parametrize("field", ["improved_prompt", "role", "directive", "framework"])
@pytest.mark.parametrize(
    "value", [_MISSING, None, "", "   ", 123, ["x"]], ids=lambda value: type(value).__name__
)
def test_missing_blank_or_non_string_required_fields_rejected(field, value):
    data = _payload()
    if value is _MISSING:
        data.pop(field)
    else:
        data[field] = value
    _assert_incomplete(json.dumps(data))


@pytest.mark.parametrize(
    ("raw_framework", "expected_framework", "fallback"),
    [
        ("chain-of-thought", "chain-of-thought", False),
        ("  Tree-Of-Thoughts  ", "tree-of-thoughts", False),
        ("Decomposition: break it down", "decomposition", False),
        ("CoT with examples", "chain-of-thought", False),
        ("role based orchestration", "role-playing", False),
        ("general", "general", False),
        ("Unrecognized Approach", "decomposition", True),
    ],
)
def test_framework_normalization_and_fallback_flag(
    raw_framework: str, expected_framework: str, fallback: bool
):
    result = _parse(_payload(framework=raw_framework))

    assert result.artifact.framework == expected_framework
    assert result.framework_raw == raw_framework.strip()
    assert result.framework_fallback_used is fallback


def test_guardrails_list_is_trimmed_and_filtered():
    result = _parse(_payload(guardrails=["  first  ", "", "   ", "second\nthird"]))
    assert result.artifact.guardrails == ("first", "second\nthird")


def test_guardrails_newline_string_is_split_trimmed_and_filtered():
    result = _parse(_payload(guardrails="  first  \n\n second \n   \nthird"))
    assert result.artifact.guardrails == ("first", "second", "third")


@pytest.mark.parametrize(
    ("guardrails", "expected"),
    [(["only one"], ("only one",)), ("just one", ("just one",))],
)
def test_single_guardrail_is_accepted_as_soft_guidance(guardrails, expected):
    result = _parse(_payload(guardrails=guardrails))
    assert result.artifact.guardrails == expected


@pytest.mark.parametrize(
    "guardrails",
    [[], ["", "   "], "", "\n \n\t", None, 123, {"a": "b"}, ["ok", 5], [None]],
)
def test_empty_blank_or_invalid_guardrails_rejected(guardrails):
    _assert_incomplete(json.dumps(_payload(guardrails=guardrails)))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0.5, 0.5),
        (1, 1.0),
        (0, 0.0),
        (1.0, 1.0),
        (0.0, 0.0),
        ("0.78", 0.78),
        (" 0.42 ", 0.42),
        ("0", 0.0),
        ("1", 1.0),
    ],
)
def test_valid_confidence_values(value, expected):
    result = _parse(_payload(confidence=value))
    assert result.artifact.confidence == expected
    assert isinstance(result.artifact.confidence, float)


@pytest.mark.parametrize(
    "value",
    [
        75,
        -0.1,
        1.01,
        "1.5",
        "-0.1",
        "bad",
        "",
        "  ",
        True,
        False,
        "NaN",
        "Inf",
        "-Inf",
        float("nan"),
        float("inf"),
        [0.5],
    ],
)
def test_invalid_confidence_values_rejected(value):
    _assert_incomplete(json.dumps(_payload(confidence=value)))


@pytest.mark.parametrize("huge_confidence", [10**400, -10**400])
def test_huge_integer_confidence_is_rejected_without_overflow(huge_confidence):
    _assert_incomplete(json.dumps(_payload(confidence=huge_confidence)))
    with pytest.raises(ValueError, match="confidence must be between 0.0 and 1.0"):
        PromptArtifact(
            improved_prompt="Act as an architect. Design a cache.",
            role="Architect",
            directive="Design a cache",
            framework="decomposition",
            guardrails=("be concise",),
            confidence=huge_confidence,
        )


def test_optional_confidence_absent_or_null_is_none():
    data = _payload()
    data.pop("confidence")
    assert _parse(data).artifact.confidence is None
    assert _parse(_payload(confidence=None)).artifact.confidence is None


def test_reasoning_optional_stripped_and_blank_becomes_none():
    assert _parse(_payload(reasoning="  why  ")).artifact.reasoning == "why"
    assert _parse(_payload(reasoning="   ")).artifact.reasoning is None
    assert _parse(_payload(reasoning="")).artifact.reasoning is None
    assert _parse(_payload(reasoning=None)).artifact.reasoning is None

    data = _payload()
    data.pop("reasoning")
    assert _parse(data).artifact.reasoning is None


@pytest.mark.parametrize("value", [123, True, ["why"], {"why": 1}])
def test_non_string_reasoning_rejected(value):
    _assert_incomplete(json.dumps(_payload(reasoning=value)))


def test_with_improved_prompt_strips_and_preserves_other_fields():
    artifact = _parse(_payload()).artifact
    updated = artifact.with_improved_prompt("  New prompt text  ")

    assert updated is not artifact
    assert updated.improved_prompt == "New prompt text"
    assert updated.role == artifact.role
    assert updated.directive == artifact.directive
    assert updated.framework == artifact.framework
    assert updated.guardrails == artifact.guardrails
    assert updated.reasoning == artifact.reasoning
    assert updated.confidence == artifact.confidence


@pytest.mark.parametrize("value", ["", "   ", "\n\t "])
def test_with_improved_prompt_rejects_blank_with_value_error(value):
    artifact = _parse(_payload()).artifact
    with pytest.raises(ValueError):
        artifact.with_improved_prompt(value)


@pytest.mark.parametrize("value", [None, 123, ["x"]])
def test_with_improved_prompt_rejects_non_string_with_value_error(value):
    artifact = _parse(_payload()).artifact
    with pytest.raises(ValueError):
        artifact.with_improved_prompt(value)  # type: ignore[arg-type]


class _Prediction:
    def __init__(self, **values: object) -> None:
        for key, value in values.items():
            setattr(self, key, value)


def _assert_incomplete_call(func, arg: object) -> None:
    with pytest.raises(LLMIncompleteResponseError) as exc_info:
        func(arg)
    exc = exc_info.value
    assert exc.http_status == 502
    assert exc.error_code == "llm_incomplete_response"
    assert str(exc) == "LLM provider returned an incomplete response."


def test_from_mapping_matches_from_json_text():
    data = _payload()
    from_mapping = PromptArtifact.from_mapping(data)
    from_json = PromptArtifact.from_json_text(json.dumps(data))
    assert from_mapping == from_json


def test_from_mapping_accepts_non_dict_mapping_and_ignores_extra_keys():
    from types import MappingProxyType

    data = MappingProxyType(_payload(unexpected="ignored"))
    result = PromptArtifact.from_mapping(data)
    assert result.artifact.role == "Architect"
    assert result.artifact.framework == "decomposition"


@pytest.mark.parametrize("value", [None, [], ["x"], "string", 42, object()])
def test_from_mapping_rejects_non_mapping(value):
    _assert_incomplete_call(PromptArtifact.from_mapping, value)


@pytest.mark.parametrize("field", ["improved_prompt", "role", "directive", "framework"])
def test_from_mapping_rejects_missing_required_fields(field):
    data = _payload()
    data.pop(field)
    _assert_incomplete_call(PromptArtifact.from_mapping, data)


@pytest.mark.parametrize(
    ("raw_framework", "expected_framework", "fallback"),
    [
        ("  Tree-Of-Thoughts  ", "tree-of-thoughts", False),
        ("CoT with examples", "chain-of-thought", False),
        ("Unrecognized Approach", "decomposition", True),
    ],
)
def test_from_mapping_normalizes_mixed_case_frameworks(
    raw_framework: str, expected_framework: str, fallback: bool
):
    result = PromptArtifact.from_mapping(_payload(framework=raw_framework))
    assert result.artifact.framework == expected_framework
    assert result.framework_raw == raw_framework.strip()
    assert result.framework_fallback_used is fallback


def test_dspy_prediction_object_attributes_are_extracted():
    prediction = _Prediction(**_payload(unexpected="ignored"))
    result = dspy_prediction_to_artifact(prediction)
    assert result.artifact.improved_prompt == "Act as an architect. Design a cache."
    assert result.artifact.role == "Architect"
    assert result.artifact.framework == "decomposition"
    assert result.artifact.confidence == 0.85


def test_dspy_prediction_mapping_is_delegated():
    data = _payload()
    assert dspy_prediction_to_artifact(data) == PromptArtifact.from_json_text(
        json.dumps(data)
    )


def test_dspy_prediction_none_is_rejected():
    _assert_incomplete_call(dspy_prediction_to_artifact, None)


@pytest.mark.parametrize("field", ["improved_prompt", "role", "directive", "framework"])
def test_dspy_prediction_missing_required_attributes_rejected(field):
    data = _payload()
    data.pop(field)
    _assert_incomplete_call(dspy_prediction_to_artifact, _Prediction(**data))


def test_dspy_prediction_missing_guardrails_rejected():
    data = _payload()
    data.pop("guardrails")
    _assert_incomplete_call(dspy_prediction_to_artifact, _Prediction(**data))


def test_dspy_prediction_ignores_extra_attributes():
    prediction = _Prediction(**_payload(extra_attr="ignored"))
    result = dspy_prediction_to_artifact(prediction)
    assert result.artifact.role == "Architect"


def test_dspy_prediction_mixed_case_framework_normalized():
    prediction = _Prediction(**_payload(framework="  Role-Playing  "))
    result = dspy_prediction_to_artifact(prediction)
    assert result.artifact.framework == "role-playing"
    assert result.framework_raw == "Role-Playing"
    assert result.framework_fallback_used is False


@pytest.mark.parametrize(
    "confidence", [True, False, float("nan"), float("inf"), float("-inf"), "NaN", 1.5]
)
def test_dspy_prediction_invalid_confidence_rejected(confidence):
    prediction = _Prediction(**_payload(confidence=confidence))
    _assert_incomplete_call(dspy_prediction_to_artifact, prediction)


class _ExplodingPrediction:
    @property
    def improved_prompt(self) -> str:
        raise RuntimeError("property boom")

    @property
    def role(self) -> str:
        return "Architect"

    @property
    def directive(self) -> str:
        return "Design"

    @property
    def framework(self) -> str:
        return "decomposition"

    @property
    def guardrails(self) -> list[str]:
        return ["be concise"]


def test_dspy_prediction_property_exception_propagates():
    with pytest.raises(RuntimeError, match="property boom"):
        dspy_prediction_to_artifact(_ExplodingPrediction())
