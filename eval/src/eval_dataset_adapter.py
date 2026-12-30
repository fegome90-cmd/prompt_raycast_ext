"""Strict loader for the canonical 40-case Phase 3 evaluation dataset.

Combines the 30 dashboard cases with the 10 complex cases and joins every row
1:1 with the deterministic manifest. Every validation failure is fail-closed and
raises :class:`EvalDatasetError` with a sanitized message.
"""

from __future__ import annotations

import json
import math
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hemdov.domain.services.complexity_analyzer import ComplexityAnalyzer

_REPO_ROOT = Path(__file__).resolve().parents[2]

CASES_JSONL_PATH = _REPO_ROOT / "dashboard/testdata/cases.jsonl"
COMPLEX_CASES_JSONL_PATH = _REPO_ROOT / "eval/datasets/complex_cases.jsonl"
MANIFEST_PATH = _REPO_ROOT / "eval/datasets/cases_v1_manifest.json"

EXPECTED_TOTAL_CASES = 40
EXPECTED_TIER_COUNTS = {"simple": 24, "moderate": 6, "complex": 10}
EXPECTED_JSON_COUNT = 4
KNOWN_TEMPLATE_IDS = frozenset({"improved_prompt_md", "json"})
EXPECTED_ASSERT_KEYS = frozenset(
    {
        "minFinalPromptLength",
        "maxQuestions",
        "minConfidence",
        "mustNotContain",
        "mustNotHavePlaceholders",
        "mustNotBeChatty",
        "shouldContain",
    }
)

PROMPT_ARTIFACT_JSON_TEMPLATE_SPEC = {
    "id": "json",
    "name": "PromptArtifact JSON Output",
    "requires_json": True,
    "markdown_sections": [],
    "type": "json",
    "required_keys": [
        "improved_prompt",
        "role",
        "directive",
        "framework",
        "guardrails",
    ],
    "actionable": False,
    "coverage_keywords": [],
}

PROMPT_TEXT_TEMPLATE_SPEC = {
    "id": "improved_prompt_md",
    "name": "Improved Prompt Text",
    "requires_json": False,
    "markdown_sections": [],
    "type": "text",
    "required_keys": [],
    "actionable": True,
    "coverage_keywords": [],
}


class EvalDatasetError(RuntimeError):
    """Raised when the canonical evaluation dataset fails validation."""


@dataclass(frozen=True, slots=True)
class EvalCase:
    """One validated, manifest-joined evaluation case."""

    case_id: str
    input: str
    context: str
    expected_complexity: str
    template_id: str
    expect_json: bool
    asserts: dict[str, Any]


def _normalize_text(text: str) -> str:
    """Normalize text for duplicate detection (matches the bundle compiler)."""
    if not isinstance(text, str):
        return ""
    normalized = unicodedata.normalize("NFKC", text)
    normalized = unicodedata.normalize("NFD", normalized)
    normalized = "".join(
        char for char in normalized if unicodedata.category(char) != "Mn"
    )
    normalized = normalized.casefold()
    normalized = "".join(
        char if char.isalnum() else " " for char in normalized
    )
    return " ".join(normalized.split())


def _require_bool(value: Any) -> bool:
    if type(value) is not bool:
        raise EvalDatasetError("asserts boolean field has invalid type")
    return value


def _validate_string_list(value: Any) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise EvalDatasetError("asserts string-list field has invalid type")
    return list(value)


def _validate_asserts(raw: Any, case_id: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise EvalDatasetError(f"Case {case_id!r}: asserts must be an object")
    keys = set(raw.keys())
    if keys != EXPECTED_ASSERT_KEYS:
        raise EvalDatasetError(
            f"Case {case_id!r}: asserts schema keys do not match the 7 required keys"
        )

    min_len = raw["minFinalPromptLength"]
    if type(min_len) is not int or min_len < 1:
        raise EvalDatasetError(
            f"Case {case_id!r}: minFinalPromptLength must be an int >= 1"
        )

    max_questions = raw["maxQuestions"]
    if type(max_questions) is not int or max_questions < 0:
        raise EvalDatasetError(
            f"Case {case_id!r}: maxQuestions must be an int >= 0"
        )

    min_confidence = raw["minConfidence"]
    if (
        isinstance(min_confidence, bool)
        or not isinstance(min_confidence, (int, float))
    ):
        raise EvalDatasetError(
            f"Case {case_id!r}: minConfidence must be a non-bool number"
        )
    if isinstance(min_confidence, int) and not (0 <= min_confidence <= 1):
        raise EvalDatasetError(
            f"Case {case_id!r}: minConfidence must be within [0.0, 1.0]"
        )
    try:
        min_confidence_value = float(min_confidence)
    except OverflowError:
        raise EvalDatasetError(
            f"Case {case_id!r}: minConfidence must be within [0.0, 1.0]"
        ) from None
    if not math.isfinite(min_confidence_value) or not (
        0.0 <= min_confidence_value <= 1.0
    ):
        raise EvalDatasetError(
            f"Case {case_id!r}: minConfidence must be within [0.0, 1.0]"
        )

    must_not_contain = _validate_string_list(raw["mustNotContain"])
    must_not_have_placeholders = _require_bool(raw["mustNotHavePlaceholders"])
    must_not_be_chatty = _require_bool(raw["mustNotBeChatty"])
    should_contain = _validate_string_list(raw["shouldContain"])

    return {
        "minFinalPromptLength": min_len,
        "maxQuestions": max_questions,
        "minConfidence": min_confidence,
        "mustNotContain": must_not_contain,
        "mustNotHavePlaceholders": must_not_have_placeholders,
        "mustNotBeChatty": must_not_be_chatty,
        "shouldContain": should_contain,
    }


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise EvalDatasetError("Eval dataset file is missing or unreadable") from None

    rows: list[dict[str, Any]] = []
    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            parsed = json.loads(stripped)
        except (json.JSONDecodeError, ValueError, RecursionError):
            raise EvalDatasetError("Eval dataset contains malformed JSONL") from None
        if not isinstance(parsed, dict):
            raise EvalDatasetError("Eval dataset JSONL row must be an object")
        rows.append(parsed)
    if not rows:
        raise EvalDatasetError("Eval dataset file is empty")
    return rows


def _load_manifest(path: Path) -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        raise EvalDatasetError("Eval manifest is missing or unreadable") from None
    except (json.JSONDecodeError, ValueError, RecursionError):
        raise EvalDatasetError("Eval manifest is not valid JSON") from None

    if not isinstance(raw, dict) or raw.get("schema_version") != "1.0":
        raise EvalDatasetError("Eval manifest schema_version is unsupported")
    cases = raw.get("cases")
    if not isinstance(cases, dict):
        raise EvalDatasetError("Eval manifest cases must be an object")
    manifest: dict[str, dict[str, Any]] = {}
    for raw_id, raw_entry in cases.items():
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise EvalDatasetError("Eval manifest contains an invalid case id")
        if not isinstance(raw_entry, dict):
            raise EvalDatasetError("Eval manifest entry must be an object")
        if "template_id" not in raw_entry:
            raise EvalDatasetError(
                f"Eval manifest case {raw_id!r}: missing template_id"
            )
        expected_complexity = raw_entry.get("expected_complexity")
        template_id = raw_entry.get("template_id")
        expect_json = raw_entry.get("expect_json")
        if expected_complexity not in EXPECTED_TIER_COUNTS:
            raise EvalDatasetError(
                f"Eval manifest case {raw_id!r}: invalid expected_complexity"
            )
        if not isinstance(template_id, str) or template_id not in KNOWN_TEMPLATE_IDS:
            raise EvalDatasetError(
                f"Eval manifest case {raw_id!r}: unknown template_id"
            )
        if type(expect_json) is not bool:
            raise EvalDatasetError(
                f"Eval manifest case {raw_id!r}: expect_json must be a boolean"
            )
        manifest[raw_id] = {
            "expected_complexity": expected_complexity,
            "template_id": template_id,
            "expect_json": expect_json,
        }
    return manifest


def _parse_case_rows(
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    parsed: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_content: set[tuple[str, str]] = set()
    for row in rows:
        case_id = row.get("id")
        if not isinstance(case_id, str) or not case_id.strip():
            raise EvalDatasetError("Eval dataset row is missing a case id")
        if case_id in seen_ids:
            raise EvalDatasetError(f"Duplicate case_id: {case_id!r}")
        seen_ids.add(case_id)

        raw_input = row.get("input")
        if not isinstance(raw_input, str) or not raw_input.strip():
            raise EvalDatasetError(f"Case {case_id!r}: input is missing or blank")
        raw_context = row.get("context", "")
        if not isinstance(raw_context, str):
            raise EvalDatasetError(f"Case {case_id!r}: context must be a string")

        normalized_key = (_normalize_text(raw_input), _normalize_text(raw_context))
        if normalized_key in seen_content:
            raise EvalDatasetError(
                f"Case {case_id!r}: duplicate normalized (input, context)"
            )
        seen_content.add(normalized_key)

        asserts = _validate_asserts(row.get("asserts"), case_id)
        parsed.append(
            {
                "case_id": case_id,
                "input": raw_input,
                "context": raw_context,
                "asserts": asserts,
            }
        )
    return parsed


def load_eval_cases(
    *,
    cases_path: Path | None = None,
    complex_cases_path: Path | None = None,
    manifest_path: Path | None = None,
) -> list[EvalCase]:
    """Load and validate the canonical 40-case dataset fail-closed."""
    dashboard_path = CASES_JSONL_PATH if cases_path is None else Path(cases_path)
    complex_path = (
        COMPLEX_CASES_JSONL_PATH
        if complex_cases_path is None
        else Path(complex_cases_path)
    )
    manifest_file = MANIFEST_PATH if manifest_path is None else Path(manifest_path)

    dashboard_rows = _load_jsonl(dashboard_path)
    complex_rows = _load_jsonl(complex_path)
    rows = _parse_case_rows([*dashboard_rows, *complex_rows])
    manifest = _load_manifest(manifest_file)

    if len(rows) != EXPECTED_TOTAL_CASES:
        raise EvalDatasetError(
            f"Expected exactly {EXPECTED_TOTAL_CASES} eval cases, got {len(rows)}"
        )

    row_ids = {row["case_id"] for row in rows}
    manifest_ids = set(manifest.keys())
    if row_ids != manifest_ids:
        missing = len(manifest_ids - row_ids)
        extra = len(row_ids - manifest_ids)
        raise EvalDatasetError(
            "Eval manifest IDs do not match dataset rows "
            f"(missing={missing}, extra={extra})"
        )

    analyzer = ComplexityAnalyzer()
    tier_counts = {tier: 0 for tier in EXPECTED_TIER_COUNTS}
    json_count = 0
    cases: list[EvalCase] = []
    for row in rows:
        case_id = row["case_id"]
        entry = manifest[case_id]
        template_id = entry["template_id"]
        expect_json = entry["expect_json"]
        if expect_json != (template_id == "json"):
            raise EvalDatasetError(
                f"Case {case_id!r}: expect_json does not match template_id"
            )
        actual_complexity = analyzer.analyze(row["input"], row["context"]).value
        if actual_complexity != entry["expected_complexity"]:
            raise EvalDatasetError(
                f"Case {case_id!r}: ComplexityAnalyzer mismatch"
            )
        tier_counts[actual_complexity] += 1
        if expect_json:
            json_count += 1
        cases.append(
            EvalCase(
                case_id=case_id,
                input=row["input"],
                context=row["context"],
                expected_complexity=actual_complexity,
                template_id=template_id,
                expect_json=expect_json,
                asserts=row["asserts"],
            )
        )

    if tier_counts != EXPECTED_TIER_COUNTS:
        raise EvalDatasetError(
            "Eval dataset tier distribution does not match "
            f"{EXPECTED_TIER_COUNTS}"
        )
    if json_count != EXPECTED_JSON_COUNT:
        raise EvalDatasetError(
            f"Expected exactly {EXPECTED_JSON_COUNT} JSON cases, got {json_count}"
        )

    return cases


# Backwards-friendly aliases for callers that prefer dataset terminology.
load_eval_dataset = load_eval_cases
load_dataset = load_eval_cases

__all__ = [
    "EvalCase",
    "EvalDatasetError",
    "KNOWN_TEMPLATE_IDS",
    "PROMPT_ARTIFACT_JSON_TEMPLATE_SPEC",
    "PROMPT_TEXT_TEMPLATE_SPEC",
    "load_eval_cases",
    "load_eval_dataset",
    "load_dataset",
]
