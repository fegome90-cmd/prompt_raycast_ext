"""Unit tests for PromptBundle and PromptDemo domain value objects."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from hemdov.domain.errors import PromptBundleError
from hemdov.domain.services.complexity_analyzer import ComplexityLevel
from hemdov.domain.value_objects import (
    BUNDLE_ID_RE,
    DEMO_ID_RE,
    PROMPT_BUNDLE_SCHEMA_VERSION,
    SHA256_HEX_RE,
    PromptBundle,
    PromptDemo,
)

_SENTINEL = "SUPER_SECRET_SENTINEL_VALUE"


def _demo_dict(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "demo_id": "demo-one",
        "complexity": "simple",
        "original_idea": "  Build a cache  ",
        "context": "  some context  ",
        "improved_prompt": "  Act as an architect.  ",
        "role": "  Architect  ",
        "directive": "  Design a cache  ",
        "framework": "decomposition",
        "guardrails": ["  be concise  ", "stay factual"],
        "reasoning": "  because  ",
        "confidence": 0.85,
    }
    data.update(overrides)
    return data


def _demo(**overrides: Any) -> PromptDemo:
    return PromptDemo.from_dict(_demo_dict(**overrides))


def _bundle_fields(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "schema_version": PROMPT_BUNDLE_SCHEMA_VERSION,
        "bundle_id": "bundle.v1",
        "instruction_version": "v2",
        "source_dataset": "eval/datasets/bundle_seed_demos.json",
        "created_at": "2026-12-30T00:00:00Z",
        "demos": (
            _demo(demo_id="simple-1", complexity="simple"),
            _demo(demo_id="moderate-1", complexity="moderate"),
            _demo(demo_id="complex-1", complexity="complex"),
        ),
    }
    fields.update(overrides)
    return fields


def _bundle_dict(**overrides: Any) -> dict[str, Any]:
    fields = _bundle_fields(**overrides)
    sha = PromptBundle.compute_content_sha256(
        schema_version=fields["schema_version"],
        bundle_id=fields["bundle_id"],
        instruction_version=fields["instruction_version"],
        source_dataset=fields["source_dataset"],
        created_at=fields["created_at"],
        demos=fields["demos"],
    )
    return {
        "schema_version": fields["schema_version"],
        "bundle_id": fields["bundle_id"],
        "instruction_version": fields["instruction_version"],
        "source_dataset": fields["source_dataset"],
        "created_at": fields["created_at"],
        "demos": [demo.to_canonical_dict() for demo in fields["demos"]],
        "content_sha256": sha,
    }


def _bundle(**overrides: Any) -> PromptBundle:
    return PromptBundle.from_dict(_bundle_dict(**overrides))


def test_public_constants_match_documented_patterns():
    assert DEMO_ID_RE.pattern == r"^[a-z0-9][a-z0-9_-]{0,63}$"
    assert BUNDLE_ID_RE.pattern == r"^[a-z0-9][a-z0-9._-]{0,63}$"
    assert SHA256_HEX_RE.pattern == r"^[0-9a-f]{64}$"
    assert PROMPT_BUNDLE_SCHEMA_VERSION == "1.0"


def test_demo_normalizes_fields_and_coerces_list_guardrails_to_tuple():
    demo = _demo()
    assert demo.demo_id == "demo-one"
    assert demo.complexity is ComplexityLevel.SIMPLE
    assert demo.original_idea == "Build a cache"
    assert demo.context == "  some context  "
    assert demo.improved_prompt == "Act as an architect."
    assert demo.role == "Architect"
    assert demo.directive == "Design a cache"
    assert demo.framework == "decomposition"
    assert demo.guardrails == ("be concise", "stay factual")
    assert isinstance(demo.guardrails, tuple)
    assert demo.reasoning == "because"
    assert demo.confidence == 0.85
    assert isinstance(demo.confidence, float)


def test_demo_accepts_empty_context():
    demo = _demo(context="")
    assert demo.context == ""


@pytest.mark.parametrize(
    "bad_id",
    [
        "",
        "-leading",
        "_leading",
        "Uppercase",
        "has space",
        "a" * 65,
        "demo-one\n",
        _SENTINEL,
    ],
)
def test_demo_id_rejects_invalid_values(bad_id):
    with pytest.raises(PromptBundleError) as exc_info:
        _demo(demo_id=bad_id)
    assert _SENTINEL not in str(exc_info.value)


@pytest.mark.parametrize("bad_id", [None, 123, ["x"]])
def test_demo_id_rejects_non_string(bad_id):
    with pytest.raises(PromptBundleError):
        _demo(demo_id=bad_id)


@pytest.mark.parametrize(
    "bad_id",
    ["", "-leading", "Uppercase", "has space", "a" * 65, "bundle.v1\n"],
)
def test_bundle_id_rejects_invalid_values(bad_id):
    fields = _bundle_fields(bundle_id=bad_id)
    sha = PromptBundle.compute_content_sha256(
        schema_version=fields["schema_version"],
        bundle_id=fields["bundle_id"],
        instruction_version=fields["instruction_version"],
        source_dataset=fields["source_dataset"],
        created_at=fields["created_at"],
        demos=fields["demos"],
    )
    with pytest.raises(PromptBundleError):
        PromptBundle(
            schema_version=fields["schema_version"],
            bundle_id=fields["bundle_id"],
            instruction_version=fields["instruction_version"],
            source_dataset=fields["source_dataset"],
            created_at=fields["created_at"],
            demos=fields["demos"],
            content_sha256=sha,
        )


@pytest.mark.parametrize("bad_complexity", ["extreme", "", "SIMPLE", None, 1])
def test_demo_rejects_invalid_complexity(bad_complexity):
    with pytest.raises(PromptBundleError):
        _demo(complexity=bad_complexity)


@pytest.mark.parametrize("bad_idea", ["", "   ", "\n\t", None, 123])
def test_demo_rejects_blank_or_non_string_original_idea(bad_idea):
    with pytest.raises(PromptBundleError):
        _demo(original_idea=bad_idea)


@pytest.mark.parametrize("bad_context", [None, 123, ["x"]])
def test_demo_rejects_non_string_context(bad_context):
    with pytest.raises(PromptBundleError):
        _demo(context=bad_context)


@pytest.mark.parametrize(
    "overrides",
    [
        {"improved_prompt": "   "},
        {"role": ""},
        {"directive": None},
        {"framework": "not-a-framework"},
        {"guardrails": []},
        {"guardrails": ["ok", 5]},
        {"reasoning": 123},
        {"confidence": True},
        {"confidence": float("nan")},
        {"confidence": float("inf")},
        {"confidence": 1.5},
        {"confidence": 10**400},
        {"confidence": -10**400},
    ],
)
def test_demo_rejects_invalid_artifact_fields(overrides):
    with pytest.raises(PromptBundleError):
        _demo(**overrides)


def test_demo_from_dict_rejects_non_mapping():
    with pytest.raises(PromptBundleError):
        PromptDemo.from_dict(["not", "a", "mapping"])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "missing", ["demo_id", "complexity", "original_idea", "context", "improved_prompt", "role", "directive", "framework", "guardrails"]
)
def test_demo_from_dict_rejects_missing_required_keys(missing):
    data = _demo_dict()
    data.pop(missing)
    with pytest.raises(PromptBundleError):
        PromptDemo.from_dict(data)


def test_demo_from_dict_rejects_extra_keys():
    data = _demo_dict(extra_key=_SENTINEL)
    with pytest.raises(PromptBundleError) as exc_info:
        PromptDemo.from_dict(data)
    assert _SENTINEL not in str(exc_info.value)


def test_demo_optional_fields_omitted_vs_none():
    data = _demo_dict()
    data.pop("reasoning")
    data.pop("confidence")
    demo = PromptDemo.from_dict(data)
    assert demo.reasoning is None
    assert demo.confidence is None

    demo_none = _demo(reasoning=None, confidence=None)
    assert demo_none.reasoning is None
    assert demo_none.confidence is None


def test_demo_to_canonical_dict_exact_keys_and_nulls():
    demo = _demo(reasoning=None, confidence=None)
    canonical = demo.to_canonical_dict()
    assert set(canonical.keys()) == {
        "demo_id",
        "complexity",
        "original_idea",
        "context",
        "improved_prompt",
        "role",
        "directive",
        "framework",
        "guardrails",
        "reasoning",
        "confidence",
    }
    assert len(canonical) == 11
    assert canonical["complexity"] == "simple"
    assert canonical["guardrails"] == ["be concise", "stay factual"]
    assert canonical["reasoning"] is None
    assert canonical["confidence"] is None


def test_demo_to_example_payload_omits_none_fields():
    demo = _demo(reasoning=None, confidence=None)
    assert demo.to_example_payload() == {
        "improved_prompt": "Act as an architect.",
        "role": "Architect",
        "directive": "Design a cache",
        "framework": "decomposition",
        "guardrails": ["be concise", "stay factual"],
    }

    full = demo.to_example_payload()
    assert "reasoning" not in full
    assert "confidence" not in full

    demo_with = _demo()
    payload = demo_with.to_example_payload()
    assert payload["reasoning"] == "because"
    assert payload["confidence"] == 0.85


def test_compute_content_sha256_is_deterministic_and_canonical():
    fields = _bundle_fields()
    first = PromptBundle.compute_content_sha256(
        schema_version=fields["schema_version"],
        bundle_id=fields["bundle_id"],
        instruction_version=fields["instruction_version"],
        source_dataset=fields["source_dataset"],
        created_at=fields["created_at"],
        demos=fields["demos"],
    )
    second = PromptBundle.compute_content_sha256(
        schema_version=fields["schema_version"],
        bundle_id=fields["bundle_id"],
        instruction_version=fields["instruction_version"],
        source_dataset=fields["source_dataset"],
        created_at=fields["created_at"],
        demos=fields["demos"],
    )
    assert first == second
    assert SHA256_HEX_RE.fullmatch(first)


def test_bundle_round_trip_to_dict_from_dict():
    original = _bundle()
    serialized = original.to_dict()
    assert set(serialized.keys()) == {
        "schema_version",
        "bundle_id",
        "instruction_version",
        "source_dataset",
        "created_at",
        "demos",
        "content_sha256",
    }
    assert len(serialized) == 7
    assert PromptBundle.from_dict(serialized) == original


@pytest.mark.parametrize(
    "mutation",
    [
        ("bundle_id", "bundle.v2"),
        ("instruction_version", "v3"),
        ("source_dataset", "eval/datasets/other.json"),
        ("created_at", "2026-12-31T00:00:00Z"),
    ],
)
def test_mutating_bundle_header_invalidates_hash(mutation):
    key, new_value = mutation
    data = _bundle_dict()
    data[key] = new_value
    with pytest.raises(PromptBundleError):
        PromptBundle.from_dict(data)


def test_mutating_schema_version_is_rejected():
    data = _bundle_dict()
    data["schema_version"] = "2.0"
    with pytest.raises(PromptBundleError):
        PromptBundle.from_dict(data)


def test_mutating_demo_fields_invalidates_hash():
    mutations = [
        ("demo_id", "demo-two"),
        ("complexity", "moderate"),
        ("original_idea", "Different idea"),
        ("context", "Different context"),
        ("improved_prompt", "Different prompt"),
        ("role", "Different role"),
        ("directive", "Different directive"),
        ("framework", "chain-of-thought"),
        ("guardrails", ["different guardrail"]),
        ("reasoning", "different reasoning"),
        ("confidence", 0.5),
        ("reasoning", None),
        ("confidence", None),
    ]
    for field, value in mutations:
        data = _bundle_dict()
        data["demos"][0][field] = value
        with pytest.raises(PromptBundleError):
            PromptBundle.from_dict(data)


def test_mutating_demo_via_direct_constructor_invalidates_hash():
    fields = _bundle_fields()
    sha = PromptBundle.compute_content_sha256(
        schema_version=fields["schema_version"],
        bundle_id=fields["bundle_id"],
        instruction_version=fields["instruction_version"],
        source_dataset=fields["source_dataset"],
        created_at=fields["created_at"],
        demos=fields["demos"],
    )
    changed_demos = (
        _demo(demo_id="simple-1", complexity="moderate"),
        *fields["demos"][1:],
    )
    with pytest.raises(PromptBundleError):
        PromptBundle(
            schema_version=fields["schema_version"],
            bundle_id=fields["bundle_id"],
            instruction_version=fields["instruction_version"],
            source_dataset=fields["source_dataset"],
            created_at=fields["created_at"],
            demos=changed_demos,
            content_sha256=sha,
        )


@pytest.mark.parametrize(
    "field", ["instruction_version", "source_dataset", "created_at"]
)
@pytest.mark.parametrize(
    "bad_value", ["", "  ", " padded", "trailing ", "a\nb", "a\rb", None, 123]
)
def test_bundle_rejects_untrimmed_or_empty_header_strings(field, bad_value):
    data = _bundle_dict()
    data[field] = bad_value
    if isinstance(bad_value, str):
        demos = tuple(PromptDemo.from_dict(item) for item in data["demos"])
        data["content_sha256"] = PromptBundle.compute_content_sha256(
            schema_version=data["schema_version"],
            bundle_id=data["bundle_id"],
            instruction_version=data["instruction_version"],
            source_dataset=data["source_dataset"],
            created_at=data["created_at"],
            demos=demos,
        )
    with pytest.raises(PromptBundleError, match=f"{field} is invalid"):
        PromptBundle.from_dict(data)


@pytest.mark.parametrize("bad_sha", ["", "abc", "A" * 64, "0" * 63, "0" * 65, "0" * 64 + "\n", None, 123])
def test_bundle_rejects_invalid_content_sha256(bad_sha):
    data = _bundle_dict()
    data["content_sha256"] = bad_sha
    with pytest.raises(PromptBundleError):
        PromptBundle.from_dict(data)


def test_bundle_rejects_duplicate_demo_ids():
    fields = _bundle_fields(
        demos=(
            _demo(demo_id="dup", complexity="simple"),
            _demo(demo_id="dup", complexity="moderate"),
        )
    )
    sha = PromptBundle.compute_content_sha256(
        schema_version=fields["schema_version"],
        bundle_id=fields["bundle_id"],
        instruction_version=fields["instruction_version"],
        source_dataset=fields["source_dataset"],
        created_at=fields["created_at"],
        demos=fields["demos"],
    )
    with pytest.raises(PromptBundleError):
        PromptBundle(
            schema_version=fields["schema_version"],
            bundle_id=fields["bundle_id"],
            instruction_version=fields["instruction_version"],
            source_dataset=fields["source_dataset"],
            created_at=fields["created_at"],
            demos=fields["demos"],
            content_sha256=sha,
        )


def test_bundle_rejects_empty_demos_and_non_tuple():
    fields = _bundle_fields(demos=())
    sha = PromptBundle.compute_content_sha256(
        schema_version=fields["schema_version"],
        bundle_id=fields["bundle_id"],
        instruction_version=fields["instruction_version"],
        source_dataset=fields["source_dataset"],
        created_at=fields["created_at"],
        demos=fields["demos"],
    )
    with pytest.raises(PromptBundleError):
        PromptBundle(
            schema_version=fields["schema_version"],
            bundle_id=fields["bundle_id"],
            instruction_version=fields["instruction_version"],
            source_dataset=fields["source_dataset"],
            created_at=fields["created_at"],
            demos=(),
            content_sha256=sha,
        )

    demo = _demo()
    with pytest.raises(PromptBundleError):
        PromptBundle(
            schema_version=PROMPT_BUNDLE_SCHEMA_VERSION,
            bundle_id="bundle.v1",
            instruction_version="v2",
            source_dataset="eval/datasets/x.json",
            created_at="2026-12-30T00:00:00Z",
            demos=[demo],  # type: ignore[arg-type]
            content_sha256=sha,
        )


def test_bundle_from_dict_rejects_non_mapping():
    with pytest.raises(PromptBundleError):
        PromptBundle.from_dict("not a mapping")  # type: ignore[arg-type]


def test_bundle_from_dict_rejects_missing_and_extra_keys():
    data = _bundle_dict()
    data["extra"] = _SENTINEL
    with pytest.raises(PromptBundleError) as exc_info:
        PromptBundle.from_dict(data)
    assert _SENTINEL not in str(exc_info.value)

    for key in list(_bundle_dict().keys()):
        missing = _bundle_dict()
        missing.pop(key)
        with pytest.raises(PromptBundleError):
            PromptBundle.from_dict(missing)


@pytest.mark.parametrize("bad_demos", ["string", 123, None, {"a": 1}])
def test_bundle_from_dict_rejects_non_sequence_demos(bad_demos):
    data = _bundle_dict()
    data["demos"] = bad_demos
    with pytest.raises(PromptBundleError):
        PromptBundle.from_dict(data)


def test_bundle_from_dict_rejects_non_mapping_demo_items():
    data = _bundle_dict()
    data["demos"] = ["not a mapping"]
    with pytest.raises(PromptBundleError):
        PromptBundle.from_dict(data)


def test_select_demos_returns_frozen_order_and_truncates():
    bundle = _bundle(
        demos=(
            _demo(demo_id="simple-1", complexity="simple"),
            _demo(demo_id="simple-2", complexity="simple"),
            _demo(demo_id="simple-3", complexity="simple"),
            _demo(demo_id="moderate-1", complexity="moderate"),
            _demo(demo_id="complex-1", complexity="complex"),
        )
    )
    selected = bundle.select_demos(ComplexityLevel.SIMPLE)
    assert [d.demo_id for d in selected] == ["simple-1", "simple-2"]
    assert bundle.select_demos(ComplexityLevel.SIMPLE, max_demos=3)[2].demo_id == "simple-3"
    assert bundle.select_demos(ComplexityLevel.SIMPLE, max_demos=10) == tuple(
        d for d in bundle.demos if d.complexity is ComplexityLevel.SIMPLE
    )


def test_select_demos_max_zero_returns_empty_tuple():
    bundle = _bundle()
    assert bundle.select_demos(ComplexityLevel.SIMPLE, max_demos=0) == ()
    assert bundle.select_demos(ComplexityLevel.COMPLEX, max_demos=0) == ()


def test_select_demos_complex_falls_back_to_moderate_in_bundle_order():
    bundle = _bundle(
        demos=(
            _demo(demo_id="moderate-1", complexity="moderate"),
            _demo(demo_id="complex-1", complexity="complex"),
            _demo(demo_id="moderate-2", complexity="moderate"),
            _demo(demo_id="simple-1", complexity="simple"),
        )
    )
    selected = bundle.select_demos(ComplexityLevel.COMPLEX, max_demos=3)
    assert [d.demo_id for d in selected] == ["complex-1", "moderate-1", "moderate-2"]


def test_select_demos_complex_prefers_complex_then_fills_moderate():
    bundle = _bundle(
        demos=(
            _demo(demo_id="moderate-1", complexity="moderate"),
            _demo(demo_id="complex-1", complexity="complex"),
            _demo(demo_id="complex-2", complexity="complex"),
        )
    )
    selected = bundle.select_demos(ComplexityLevel.COMPLEX, max_demos=2)
    assert [d.demo_id for d in selected] == ["complex-1", "complex-2"]


@pytest.mark.parametrize("bad_complexity", ["simple", "complex", None, 1, "SIMPLE"])
def test_select_demos_rejects_non_complexity_level(bad_complexity):
    bundle = _bundle()
    with pytest.raises(PromptBundleError):
        bundle.select_demos(bad_complexity)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_max", [True, False, -1, -5, 1.5, "2", None])
def test_select_demos_rejects_invalid_max_demos(bad_max):
    bundle = _bundle()
    with pytest.raises(PromptBundleError):
        bundle.select_demos(ComplexityLevel.SIMPLE, max_demos=bad_max)  # type: ignore[arg-type]


def test_error_messages_are_sanitized_never_echo_untrusted_values():
    cases = [
        lambda: _demo(demo_id=_SENTINEL),
        lambda: _demo(complexity=_SENTINEL),
        lambda: _demo(framework=_SENTINEL),
        lambda: _demo(confidence=_SENTINEL),
        lambda: _demo(original_idea="   "),
        lambda: PromptDemo.from_dict(_demo_dict(demo_id=_SENTINEL)),
        lambda: PromptDemo.from_dict(_demo_dict(extra=_SENTINEL)),
    ]
    for builder in cases:
        with pytest.raises(PromptBundleError) as exc_info:
            builder()
        assert _SENTINEL not in str(exc_info.value)

    data = _bundle_dict()
    data["bundle_id"] = _SENTINEL
    with pytest.raises(PromptBundleError) as exc_info:
        PromptBundle.from_dict(data)
    assert _SENTINEL not in str(exc_info.value)

    data = _bundle_dict()
    data["extra"] = _SENTINEL
    with pytest.raises(PromptBundleError) as exc_info:
        PromptBundle.from_dict(data)
    assert _SENTINEL not in str(exc_info.value)


def test_bundle_demo_payload_is_json_serializable():
    data = _bundle_dict()
    json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert copy.deepcopy(data) == data
