"""Validation tests for the canonical 40-case Phase 3 eval dataset adapter."""

from __future__ import annotations

import copy
import json
import os
from collections import Counter
from pathlib import Path
from typing import Any, Callable

import pytest

os.environ.setdefault("HEMDOV_DISABLE_DOTENV", "1")
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
os.environ.setdefault("PYTHON_DOTENV_DISABLED", "1")

from eval.src.eval_dataset_adapter import (
    PROMPT_ARTIFACT_JSON_TEMPLATE_SPEC,
    PROMPT_TEXT_TEMPLATE_SPEC,
    EvalDatasetError,
    load_eval_cases,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_CASES_PATH = _REPO_ROOT / "dashboard/testdata/cases.jsonl"
_COMPLEX_PATH = _REPO_ROOT / "eval/datasets/complex_cases.jsonl"
_MANIFEST_PATH = _REPO_ROOT / "eval/datasets/cases_v1_manifest.json"
_ASSERT_KEYS = (
    "minFinalPromptLength",
    "maxQuestions",
    "minConfidence",
    "mustNotContain",
    "mustNotHavePlaceholders",
    "mustNotBeChatty",
    "shouldContain",
)


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )


def _load_manifest() -> dict[str, Any]:
    return json.loads(_MANIFEST_PATH.read_text(encoding="utf-8"))


def _write_manifest(path: Path, manifest: dict[str, Any]) -> None:
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")


def _variant(
    tmp_path: Path,
    *,
    dashboard_mutator: Callable[[list[dict[str, Any]]], None] | None = None,
    complex_mutator: Callable[[list[dict[str, Any]]], None] | None = None,
    manifest_mutator: Callable[[dict[str, Any]], None] | None = None,
) -> list[Any]:
    dashboard_rows = _load_jsonl(_CASES_PATH)
    complex_rows = _load_jsonl(_COMPLEX_PATH)
    manifest = _load_manifest()
    if dashboard_mutator is not None:
        dashboard_mutator(dashboard_rows)
    if complex_mutator is not None:
        complex_mutator(complex_rows)
    if manifest_mutator is not None:
        manifest_mutator(manifest)
    dashboard_path = tmp_path / "cases.jsonl"
    complex_path = tmp_path / "complex_cases.jsonl"
    manifest_path = tmp_path / "manifest.json"
    _write_jsonl(dashboard_path, dashboard_rows)
    _write_jsonl(complex_path, complex_rows)
    _write_manifest(manifest_path, manifest)
    return [dashboard_path, complex_path, manifest_path]


def test_real_dataset_counts_and_template_specs() -> None:
    cases = load_eval_cases()
    assert len(cases) == 40
    assert Counter(case.expected_complexity for case in cases) == {
        "simple": 24,
        "moderate": 6,
        "complex": 10,
    }
    json_cases = [case for case in cases if case.expect_json]
    assert len(json_cases) == 4
    assert [case.case_id for case in json_cases] == [
        "complex-007",
        "complex-008",
        "complex-009",
        "complex-010",
    ]
    assert all(case.template_id == "json" for case in json_cases)
    assert len({case.case_id for case in cases}) == 40
    for case in cases:
        assert case.template_id in {"improved_prompt_md", "json"}
        assert case.expect_json == (case.template_id == "json")
        assert set(case.asserts.keys()) == set(_ASSERT_KEYS)
        assert case.input.strip()
    assert PROMPT_ARTIFACT_JSON_TEMPLATE_SPEC == {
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
    assert PROMPT_TEXT_TEMPLATE_SPEC == {
        "id": "improved_prompt_md",
        "name": "Improved Prompt Text",
        "requires_json": False,
        "markdown_sections": [],
        "type": "text",
        "required_keys": [],
        "actionable": True,
        "coverage_keywords": [],
    }


def test_missing_template_label_rejected(tmp_path: Path) -> None:
    def mutate(manifest: dict[str, Any]) -> None:
        del manifest["cases"]["good-001"]["template_id"]

    paths = _variant(tmp_path, manifest_mutator=mutate)
    with pytest.raises(EvalDatasetError):
        load_eval_cases(
            cases_path=paths[0],
            complex_cases_path=paths[1],
            manifest_path=paths[2],
        )


def test_unknown_template_id_rejected(tmp_path: Path) -> None:
    def mutate(manifest: dict[str, Any]) -> None:
        manifest["cases"]["good-001"]["template_id"] = "xml"

    paths = _variant(tmp_path, manifest_mutator=mutate)
    with pytest.raises(EvalDatasetError):
        load_eval_cases(
            cases_path=paths[0],
            complex_cases_path=paths[1],
            manifest_path=paths[2],
        )


def test_duplicate_case_id_rejected(tmp_path: Path) -> None:
    def mutate(rows: list[dict[str, Any]]) -> None:
        duplicate = copy.deepcopy(rows[0])
        duplicate["input"] = "distinct duplicated id row"
        rows.append(duplicate)

    paths = _variant(tmp_path, dashboard_mutator=mutate)
    with pytest.raises(EvalDatasetError):
        load_eval_cases(
            cases_path=paths[0],
            complex_cases_path=paths[1],
            manifest_path=paths[2],
        )


def test_duplicate_normalized_input_context_rejected(tmp_path: Path) -> None:
    dashboard_first = _load_jsonl(_CASES_PATH)[0]

    def mutate(rows: list[dict[str, Any]]) -> None:
        # Same text with different accents/case/punctuation normalizes identically.
        rows[0]["input"] = dashboard_first["input"].upper() + "!!"
        rows[0].pop("context", None)

    paths = _variant(tmp_path, complex_mutator=mutate)
    with pytest.raises(EvalDatasetError):
        load_eval_cases(
            cases_path=paths[0],
            complex_cases_path=paths[1],
            manifest_path=paths[2],
        )


@pytest.mark.parametrize("mode", ["missing", "extra"])
def test_manifest_id_mismatch_rejected(tmp_path: Path, mode: str) -> None:
    def mutate(manifest: dict[str, Any]) -> None:
        if mode == "missing":
            del manifest["cases"]["good-001"]
        else:
            manifest["cases"]["ghost-001"] = {
                "expected_complexity": "simple",
                "template_id": "improved_prompt_md",
                "expect_json": False,
            }

    paths = _variant(tmp_path, manifest_mutator=mutate)
    with pytest.raises(EvalDatasetError):
        load_eval_cases(
            cases_path=paths[0],
            complex_cases_path=paths[1],
            manifest_path=paths[2],
        )


def test_wrong_tier_count_rejected(tmp_path: Path) -> None:
    long_input = "x" * 400 + " architectural framework pipeline system api"

    def mutate_dashboard(rows: list[dict[str, Any]]) -> None:
        rows[0]["input"] = long_input

    def mutate_manifest(manifest: dict[str, Any]) -> None:
        manifest["cases"]["good-001"]["expected_complexity"] = "complex"

    paths = _variant(
        tmp_path,
        dashboard_mutator=mutate_dashboard,
        manifest_mutator=mutate_manifest,
    )
    with pytest.raises(EvalDatasetError):
        load_eval_cases(
            cases_path=paths[0],
            complex_cases_path=paths[1],
            manifest_path=paths[2],
        )


def test_zero_json_cases_rejected(tmp_path: Path) -> None:
    def mutate(manifest: dict[str, Any]) -> None:
        for case_id in ("complex-007", "complex-008", "complex-009", "complex-010"):
            manifest["cases"][case_id] = {
                "expected_complexity": "complex",
                "template_id": "improved_prompt_md",
                "expect_json": False,
            }

    paths = _variant(tmp_path, manifest_mutator=mutate)
    with pytest.raises(EvalDatasetError):
        load_eval_cases(
            cases_path=paths[0],
            complex_cases_path=paths[1],
            manifest_path=paths[2],
        )


def test_expect_json_template_mismatch_rejected(tmp_path: Path) -> None:
    def mutate(manifest: dict[str, Any]) -> None:
        manifest["cases"]["complex-007"]["expect_json"] = False

    paths = _variant(tmp_path, manifest_mutator=mutate)
    with pytest.raises(EvalDatasetError):
        load_eval_cases(
            cases_path=paths[0],
            complex_cases_path=paths[1],
            manifest_path=paths[2],
        )


@pytest.mark.parametrize("missing_key", _ASSERT_KEYS)
def test_asserts_missing_any_key_rejected(tmp_path: Path, missing_key: str) -> None:
    def mutate(rows: list[dict[str, Any]]) -> None:
        del rows[0]["asserts"][missing_key]

    paths = _variant(tmp_path, dashboard_mutator=mutate)
    with pytest.raises(EvalDatasetError):
        load_eval_cases(
            cases_path=paths[0],
            complex_cases_path=paths[1],
            manifest_path=paths[2],
        )


@pytest.mark.parametrize(
    "asserts_update",
    [
        {"minConfidence": True},
        {"minConfidence": 1.01},
        {"minConfidence": -0.01},
        {"minConfidence": 10**400},
        {"minConfidence": -10**400},
        {"minConfidence": "0.5"},
        {"minFinalPromptLength": 0},
        {"minFinalPromptLength": True},
        {"minFinalPromptLength": 5.0},
        {"maxQuestions": -1},
        {"maxQuestions": False},
        {"mustNotContain": "as an ai"},
        {"mustNotContain": ["ok", 1]},
        {"mustNotHavePlaceholders": 1},
        {"mustNotBeChatty": "true"},
        {"shouldContain": "term"},
        {"shouldContain": [1]},
    ],
)
def test_invalid_asserts_schema_rejected(
    tmp_path: Path, asserts_update: dict[str, Any]
) -> None:
    def mutate(rows: list[dict[str, Any]]) -> None:
        rows[0]["asserts"].update(asserts_update)

    paths = _variant(tmp_path, dashboard_mutator=mutate)
    with pytest.raises(EvalDatasetError):
        load_eval_cases(
            cases_path=paths[0],
            complex_cases_path=paths[1],
            manifest_path=paths[2],
        )


def test_non_dict_asserts_rejected(tmp_path: Path) -> None:
    def mutate(rows: list[dict[str, Any]]) -> None:
        rows[0]["asserts"] = ["not", "a", "dict"]

    paths = _variant(tmp_path, dashboard_mutator=mutate)
    with pytest.raises(EvalDatasetError):
        load_eval_cases(
            cases_path=paths[0],
            complex_cases_path=paths[1],
            manifest_path=paths[2],
        )


@pytest.mark.parametrize("bad_input", ["", "   ", None])
def test_missing_or_blank_input_rejected(
    tmp_path: Path, bad_input: Any
) -> None:
    def mutate(rows: list[dict[str, Any]]) -> None:
        if bad_input is None:
            rows[0].pop("input", None)
        else:
            rows[0]["input"] = bad_input

    paths = _variant(tmp_path, dashboard_mutator=mutate)
    with pytest.raises(EvalDatasetError):
        load_eval_cases(
            cases_path=paths[0],
            complex_cases_path=paths[1],
            manifest_path=paths[2],
        )


def test_complexity_analyzer_mismatch_rejected(tmp_path: Path) -> None:
    def mutate(manifest: dict[str, Any]) -> None:
        manifest["cases"]["good-001"]["expected_complexity"] = "complex"

    paths = _variant(tmp_path, manifest_mutator=mutate)
    with pytest.raises(EvalDatasetError):
        load_eval_cases(
            cases_path=paths[0],
            complex_cases_path=paths[1],
            manifest_path=paths[2],
        )
