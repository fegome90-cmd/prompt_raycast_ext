"""Tests for lazy eval package init and offline prompt bundle compilation."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

# Keep standalone pytest runs offline even when the caller sets no shell env.
os.environ.setdefault("HEMDOV_DISABLE_DOTENV", "1")
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
os.environ.setdefault("PYTHON_DOTENV_DISABLED", "1")

from hemdov.application.prompt_instructions import INSTRUCTION_VERSION
from hemdov.domain.enums import FrameworkType
from hemdov.infrastructure.config import Settings
from hemdov.infrastructure.llm.prompt_bundle_loader import load_prompt_bundle

_REPO_ROOT = Path(__file__).resolve().parents[1]
_GUARD_KEYS = (
    "HEMDOV_DISABLE_DOTENV",
    "LITELLM_LOCAL_MODEL_COST_MAP",
    "LITELLM_MODE",
    "PYTHON_DOTENV_DISABLED",
)
_LAZY_EXPORTS = [
    "PromptImprover",
    "PromptImproverZeroShot",
    "compile_prompt_improver",
    "prompt_improver_metric",
    "load_prompt_improvement_examples",
]


def _clean_env(**overrides: str) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key not in _GUARD_KEYS}
    env.update(overrides)
    return env


def _run_compiler(*args: object, env: dict[str, str] | None = None) -> Any:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "eval.src.prompt_bundle_compiler",
            *[str(arg) for arg in args],
        ],
        cwd=_REPO_ROOT,
        env=_clean_env() if env is None else env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _normalize_for_test(text: str) -> str:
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


def _digest_for_test(idea: str, context: str) -> str:
    return hashlib.sha256(
        f"{_normalize_for_test(idea)}|{_normalize_for_test(context)}".encode(
            "utf-8"
        )
    ).hexdigest()[:10]


def _artifact_fields() -> dict[str, Any]:
    return {
        "improved_prompt": (
            "Act as a precise assistant and produce a concise structured prompt."
        ),
        "role": "Precise assistant",
        "directive": "Produce a concise structured prompt",
        "framework": "decomposition",
        "guardrails": [
            "stay concise",
            "avoid speculation",
            "ask for missing context",
        ],
    }


def _valid_dspy_records() -> list[dict[str, Any]]:
    fields = _artifact_fields()
    simple_idea = "Sketch a welcome note for the team retreat"
    moderate_idea = (
        "Outline a migration plan for a design system documentation portal"
    )
    moderate_context = (
        "It should cover naming conventions and review checkpoints for two teams."
    )
    complex_idea = (
        "Draft a comprehensive onboarding curriculum for new site reliability "
        "engineers that covers incident command, observability dashboards, "
        "escalation paths, weekly game days, assessment rubrics, and mentorship "
        "checkpoints across the first ninety days."
    )
    complex_context = (
        "The team operates a multi-region platform and wants consistent "
        "readiness across three time zones."
    )
    return [
        {
            "idea": simple_idea,
            "context": "",
            **fields,
            "metadata": {"case_id": "Simple Flat"},
        },
        {
            "inputs": {
                "original_idea": moderate_idea,
                "context": moderate_context,
            },
            "outputs": dict(fields),
            "metadata": {"case_id": "moderate-nested"},
        },
        {
            "inputs": {
                "original_idea": complex_idea,
                "context": complex_context,
            },
            "outputs": dict(fields),
            "metadata": {"case_id": "complex-nested"},
        },
        {
            "original_idea": "List three snack ideas for the afternoon workshop",
            "context": "",
            **fields,
            "metadata": {"case_id": "dup-case"},
        },
        {
            "original_idea": "Name two playlist songs for the Friday commute",
            "context": "",
            **fields,
            "metadata": {"case_id": "dup-case"},
        },
        {
            "original_idea": "Send a thank you note to the design guild",
            "context": "",
            **fields,
            "metadata": "not-a-dict",
            "case_id": "Top Level Case",
        },
        {
            "original_idea": "Plan a picnic menu for the summer offsite",
            "context": "",
            **fields,
            "case_id": "Absent Meta",
        },
        {
            "original_idea": "Write a short poem about winter mornings",
            "context": "",
            **fields,
        },
    ]


def test_lazy_package_import_does_not_load_dspy_or_litellm() -> None:
    script = (
        "import sys\n"
        "import eval.src as mod\n"
        "assert 'dspy' not in sys.modules\n"
        "assert 'litellm' not in sys.modules\n"
        f"expected = {_LAZY_EXPORTS!r}\n"
        "assert mod.__all__ == expected\n"
        "assert set(expected).issubset(set(dir(mod)))\n"
        "try:\n"
        "    mod.unknown_attribute\n"
        "    raise SystemExit(3)\n"
        "except AttributeError:\n"
        "    pass\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=_REPO_ROOT,
        env=_clean_env(),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr


def test_lazy_package_exports_resolve_on_demand() -> None:
    script = (
        "import eval.src as mod\n"
        f"names = {_LAZY_EXPORTS!r}\n"
        "for name in names:\n"
        "    value = getattr(mod, name)\n"
        "    assert value is not None, name\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=_REPO_ROOT,
        env=_clean_env(
            HEMDOV_DISABLE_DOTENV="1",
            LITELLM_LOCAL_MODEL_COST_MAP="True",
            LITELLM_MODE="PRODUCTION",
            PYTHON_DOTENV_DISABLED="1",
        ),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr


def test_standalone_compiler_build_is_byte_identical(tmp_path: Path) -> None:
    output = tmp_path / "prompt_bundle_v1.json"
    proc = _run_compiler("--output", output)
    assert proc.returncode == 0, proc.stderr

    committed = _REPO_ROOT / "models/prompt_bundle_v1.json"
    assert output.read_bytes() == committed.read_bytes()
    file_sha = hashlib.sha256(committed.read_bytes()).hexdigest()
    assert file_sha in proc.stdout
    bundle = json.loads(committed.read_text(encoding="utf-8"))
    assert bundle["content_sha256"] in proc.stdout


def test_fewshot_train_is_rejected_for_leakage(tmp_path: Path) -> None:
    output = tmp_path / "out.json"
    proc = _run_compiler(
        "--source",
        "datasets/exports/fewshot-train.json",
        "--output",
        output,
        "--created-at",
        "2026-12-30T00:00:00Z",
    )
    assert proc.returncode == 2
    assert not output.exists()


def test_near_duplicate_accent_and_punctuation_malformed_row_rejected(
    tmp_path: Path,
) -> None:
    source = tmp_path / "near.json"
    source.write_text(
        json.dumps(
            [
                {
                    "original_idea": "Documenta una funcion en TypeScript...!",
                    "context": "",
                }
            ]
        ),
        encoding="utf-8",
    )
    output = tmp_path / "out.json"
    proc = _run_compiler(
        "--source",
        source,
        "--output",
        output,
        "--created-at",
        "2026-12-30T00:00:00Z",
    )
    assert proc.returncode == 2
    assert not output.exists()


def test_near_duplicate_jaccard_malformed_row_rejected(tmp_path: Path) -> None:
    first_line = (
        _REPO_ROOT / "eval/datasets/complex_cases.jsonl"
    ).read_text(encoding="utf-8").splitlines()[0]
    eval_row = json.loads(first_line)
    eval_norm = _normalize_for_test(eval_row["input"])
    tokens = eval_norm.split()
    unique_tokens = list(dict.fromkeys(tokens))
    assert len(unique_tokens) >= 10
    dropped = unique_tokens[-1]
    candidate = " ".join(token for token in tokens if token != dropped) + " zzz"
    candidate_norm = _normalize_for_test(candidate)
    candidate_tokens = set(candidate_norm.split())
    eval_tokens = set(tokens)
    jaccard = len(candidate_tokens & eval_tokens) / len(
        candidate_tokens | eval_tokens
    )
    assert candidate_norm != eval_norm
    assert jaccard >= 0.80

    source = tmp_path / "jaccard.json"
    source.write_text(
        json.dumps([{"original_idea": candidate, "context": ""}]),
        encoding="utf-8",
    )
    output = tmp_path / "out.json"
    proc = _run_compiler(
        "--source",
        source,
        "--output",
        output,
        "--created-at",
        "2026-12-30T00:00:00Z",
    )
    assert proc.returncode == 2
    assert not output.exists()


def _valid_three_tier_control() -> list[dict[str, Any]]:
    return _valid_dspy_records()[:3]


def _overlap_row(kind: str) -> dict[str, Any]:
    first_line = (
        _REPO_ROOT / "eval/datasets/complex_cases.jsonl"
    ).read_text(encoding="utf-8").splitlines()[0]
    eval_row = json.loads(first_line)
    eval_input = eval_row["input"]
    if kind == "exact":
        return {
            "original_idea": eval_input.upper() + "!!!",
            "context": "",
            **_artifact_fields(),
        }
    if kind == "near_duplicate":
        tokens = _normalize_for_test(eval_input).split()
        unique_tokens = list(dict.fromkeys(tokens))
        dropped = unique_tokens[-1]
        candidate = (
            " ".join(token for token in tokens if token != dropped) + " zzz"
        )
        return {
            "original_idea": candidate,
            "context": "",
            **_artifact_fields(),
        }
    if kind == "malformed":
        return {"original_idea": eval_input, "context": ""}
    raise AssertionError(kind)


@pytest.mark.parametrize("kind", ["exact", "near_duplicate", "malformed"])
def test_leakage_overlap_is_mutation_sensitive_with_valid_control(
    tmp_path: Path, kind: str
) -> None:
    control = _valid_three_tier_control()
    control_source = tmp_path / "control.json"
    control_source.write_text(json.dumps(control), encoding="utf-8")
    control_output = tmp_path / "control-out.json"
    control_proc = _run_compiler(
        "--source",
        control_source,
        "--output",
        control_output,
        "--created-at",
        "2026-12-30T00:00:00Z",
    )
    assert control_proc.returncode == 0, control_proc.stderr
    assert control_output.exists()
    bundle = json.loads(control_output.read_text(encoding="utf-8"))
    assert {demo["complexity"] for demo in bundle["demos"]} == {
        "simple",
        "moderate",
        "complex",
    }

    overlapping_source = tmp_path / "overlapping.json"
    overlapping_source.write_text(
        json.dumps([*control, _overlap_row(kind)]), encoding="utf-8"
    )
    overlapping_output = tmp_path / "overlapping-out.json"
    overlapping_proc = _run_compiler(
        "--source",
        overlapping_source,
        "--output",
        overlapping_output,
        "--created-at",
        "2026-12-30T00:00:00Z",
    )
    assert overlapping_proc.returncode == 2
    assert not overlapping_output.exists()
    stderr_lower = overlapping_proc.stderr.lower()
    assert "overlap" in stderr_lower
    assert "insufficient" not in stderr_lower
    assert "required complexity tier" not in stderr_lower

    restored_source = tmp_path / "restored.json"
    restored_source.write_text(json.dumps(control), encoding="utf-8")
    restored_output = tmp_path / "restored-out.json"
    restored_proc = _run_compiler(
        "--source",
        restored_source,
        "--output",
        restored_output,
        "--created-at",
        "2026-12-30T00:00:00Z",
    )
    assert restored_proc.returncode == 0, restored_proc.stderr
    assert restored_output.exists()


def test_extra_excludes_are_additive_and_cannot_disable_canonical(
    tmp_path: Path,
) -> None:
    extra = tmp_path / "extra.jsonl"
    extra.write_text(
        json.dumps({"input": "Plant tulips in autumn for spring blooms"}) + "\n",
        encoding="utf-8",
    )
    output = tmp_path / "out.json"
    proc = _run_compiler(
        "--source",
        "datasets/exports/fewshot-train.json",
        "--output",
        output,
        "--created-at",
        "2026-12-30T00:00:00Z",
        "--extra-exclude-eval-datasets",
        extra,
    )
    assert proc.returncode == 2
    assert not output.exists()


@pytest.mark.parametrize("kind", ["missing", "empty", "malformed"])
def test_invalid_extra_exclude_paths_rejected(
    tmp_path: Path, kind: str
) -> None:
    extra = tmp_path / "extra.jsonl"
    if kind == "empty":
        extra.write_text("", encoding="utf-8")
    elif kind == "malformed":
        extra.write_text("{not json\n", encoding="utf-8")
    output = tmp_path / "out.json"
    proc = _run_compiler(
        "--output",
        output,
        "--extra-exclude-eval-datasets",
        extra,
    )
    assert proc.returncode == 2
    assert not output.exists()


@pytest.mark.parametrize("kind", ["missing", "empty", "malformed"])
def test_invalid_canonical_eval_dataset_rejected(
    tmp_path: Path, kind: str
) -> None:
    bad_canonical = tmp_path / "canonical.jsonl"
    if kind == "empty":
        bad_canonical.write_text("", encoding="utf-8")
    elif kind == "malformed":
        bad_canonical.write_text("not-json\n", encoding="utf-8")
    output = tmp_path / "out.json"
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "import eval.src.prompt_bundle_compiler as compiler\n"
        "compiler.CANONICAL_EXCLUDE_EVAL_DATASETS = (Path(sys.argv[1]),)\n"
        "raise SystemExit(compiler.main(['--output', sys.argv[2]]))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script, str(bad_canonical), str(output)],
        cwd=_REPO_ROOT,
        env=_clean_env(),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 2
    assert not output.exists()


def test_min_per_tier_greater_than_max_per_tier_rejected(
    tmp_path: Path,
) -> None:
    output = tmp_path / "out.json"
    proc = _run_compiler(
        "--output",
        output,
        "--min-per-tier",
        "3",
        "--max-per-tier",
        "2",
    )
    assert proc.returncode == 2
    assert not output.exists()


def test_missing_created_at_on_dspy_trainset_rejected(tmp_path: Path) -> None:
    source = tmp_path / "train.json"
    source.write_text(json.dumps(_valid_dspy_records()), encoding="utf-8")
    output = tmp_path / "out.json"
    proc = _run_compiler(
        "--source",
        source,
        "--output",
        output,
        "--max-per-tier",
        "10",
    )
    assert proc.returncode == 2
    assert not output.exists()


@pytest.mark.parametrize(
    "bad_created_at",
    [
        "2026-12-30T00:00:00+02:00",
        "2026-12-30T00:00:00",
        "2026-12-30",
    ],
)
def test_invalid_non_utc_created_at_rejected(
    tmp_path: Path, bad_created_at: str
) -> None:
    output = tmp_path / "out.json"
    proc = _run_compiler(
        "--output",
        output,
        "--created-at",
        bad_created_at,
    )
    assert proc.returncode == 2
    assert not output.exists()


def test_dspy_flat_nested_ids_collision_and_source_dataset(
    tmp_path: Path,
) -> None:
    source = tmp_path / "trainset.json"
    source.write_text(
        json.dumps(_valid_dspy_records()),
        encoding="utf-8",
    )
    output = tmp_path / "out.json"
    proc = _run_compiler(
        "--source",
        source,
        "--output",
        output,
        "--max-per-tier",
        "10",
        "--created-at",
        "2026-12-30T01:02:03Z",
    )
    assert proc.returncode == 0, proc.stderr

    bundle = json.loads(output.read_text(encoding="utf-8"))
    demos = {demo["demo_id"]: demo for demo in bundle["demos"]}
    assert bundle["source_dataset"] == "trainset.json"
    assert bundle["created_at"] == "2026-12-30T01:02:03Z"
    assert bundle["instruction_version"] == INSTRUCTION_VERSION
    assert bundle["bundle_id"] == "prompt-bundle-v1"

    assert demos["simple-flat"]["complexity"] == "simple"
    assert demos["moderate-nested"]["complexity"] == "moderate"
    assert demos["complex-nested"]["complexity"] == "complex"
    assert "top-level-case" in demos
    assert "absent-meta" in demos

    digest_a = _digest_for_test(
        "List three snack ideas for the afternoon workshop", ""
    )
    digest_b = _digest_for_test(
        "Name two playlist songs for the Friday commute", ""
    )
    high_digest = max(digest_a, digest_b)
    assert "dup-case" in demos
    assert f"dup-case-{high_digest}" in demos
    assert len(set(demos)) == len(bundle["demos"])

    fallback_digest = _digest_for_test(
        "Write a short poem about winter mornings", ""
    )
    assert f"simple-{fallback_digest}" in demos


def test_repo_relative_source_dataset_for_dspy_source(tmp_path: Path) -> None:
    fake_root = tmp_path / "repo"
    nested = fake_root / "sub"
    nested.mkdir(parents=True)
    source = nested / "train.json"
    source.write_text(json.dumps(_valid_dspy_records()), encoding="utf-8")
    output = tmp_path / "out.json"
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "import eval.src.prompt_bundle_compiler as compiler\n"
        "compiler._REPO_ROOT = Path(sys.argv[1])\n"
        "raise SystemExit(compiler.main([\n"
        "    '--source', sys.argv[2], '--output', sys.argv[3],\n"
        "    '--max-per-tier', '10', '--created-at', '2026-12-30T01:02:03Z',\n"
        "]))\n"
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(fake_root),
            str(source),
            str(output),
        ],
        cwd=_REPO_ROOT,
        env=_clean_env(),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    bundle = json.loads(output.read_text(encoding="utf-8"))
    assert bundle["source_dataset"] == "sub/train.json"
    assert str(tmp_path) not in bundle["source_dataset"]


def test_curated_seed_declared_complexity_mismatch_rejected(
    tmp_path: Path,
) -> None:
    seed = json.loads(
        (_REPO_ROOT / "eval/datasets/bundle_seed_demos.json").read_text(
            encoding="utf-8"
        )
    )
    seed["demos"][0]["declared_complexity"] = "complex"
    source = tmp_path / "seed.json"
    source.write_text(json.dumps(seed, ensure_ascii=False), encoding="utf-8")
    output = tmp_path / "out.json"
    proc = _run_compiler("--source", source, "--output", output)
    assert proc.returncode == 2
    assert not output.exists()


def test_compiled_bundle_loads_with_expected_contract() -> None:
    bundle_path = _REPO_ROOT / "models/prompt_bundle_v1.json"
    file_sha = hashlib.sha256(bundle_path.read_bytes()).hexdigest()
    settings = Settings(
        PROMPT_BUNDLE_PATH="models/prompt_bundle_v1.json",
        PROMPT_BUNDLE_SHA256=file_sha,
        _env_file=None,
    )
    loaded = load_prompt_bundle(
        settings, expected_instruction_version=INSTRUCTION_VERSION
    )

    assert loaded is not None
    assert loaded.file_sha256 == file_sha
    bundle = loaded.bundle
    assert bundle.schema_version == "1.0"
    assert bundle.bundle_id == "prompt-bundle-v1"
    assert bundle.instruction_version == INSTRUCTION_VERSION
    assert bundle.source_dataset == "curated-bilingual-seed-v1"
    assert bundle.created_at == "2026-12-30T00:00:00Z"
    assert len(bundle.demos) == 9
    counts = Counter(demo.complexity.value for demo in bundle.demos)
    assert counts == {"simple": 3, "moderate": 3, "complex": 3}
    assert {demo.framework for demo in bundle.demos} == {
        framework.value for framework in FrameworkType
    }


def test_compiler_rejects_unencodable_surrogate_with_exit_2(tmp_path: Path) -> None:
    seed = json.loads(
        (_REPO_ROOT / "eval/datasets/bundle_seed_demos.json").read_text(
            encoding="utf-8"
        )
    )
    seed["demos"][0]["improved_prompt"] = "\ud800"
    source = tmp_path / "bad-surrogate.json"
    source.write_text(json.dumps(seed, ensure_ascii=True), encoding="utf-8")
    output = tmp_path / "out.json"
    proc = _run_compiler("--source", source, "--output", output)
    assert proc.returncode == 2
    assert "unencodable UTF-8" in proc.stderr
    assert "Traceback" not in proc.stderr
    assert not output.exists()


def test_compiler_rejects_oversized_serialized_bundle_preserving_output(
    tmp_path: Path,
) -> None:
    from hemdov.infrastructure.llm.prompt_bundle_loader import MAX_BUNDLE_BYTES

    seed = json.loads(
        (_REPO_ROOT / "eval/datasets/bundle_seed_demos.json").read_text(
            encoding="utf-8"
        )
    )
    seed["demos"][0]["improved_prompt"] = "x" * MAX_BUNDLE_BYTES
    source = tmp_path / "oversized.json"
    source.write_text(json.dumps(seed, ensure_ascii=False), encoding="utf-8")
    output = tmp_path / "bundle.json"
    output.write_text("PREVIOUS_BUNDLE_SENTINEL", encoding="utf-8")
    proc = _run_compiler("--source", source, "--output", output)
    assert proc.returncode == 2
    assert "maximum size" in proc.stderr
    assert output.read_text(encoding="utf-8") == "PREVIOUS_BUNDLE_SENTINEL"


def test_compiler_preserves_existing_bundle_on_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse
    import eval.src.prompt_bundle_compiler as compiler

    output = tmp_path / "bundle.json"
    output.write_text("EXISTING_BUNDLE_OK", encoding="utf-8")

    def _boom(_src: Path | str, _dst: Path | str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(compiler.os, "replace", _boom)
    args = argparse.Namespace(
        source=str(_REPO_ROOT / "eval/datasets/bundle_seed_demos.json"),
        output=str(output),
        bundle_id="prompt-bundle-v1",
        max_per_tier=3,
        min_per_tier=1,
        extra_exclude_eval_datasets=[],
        created_at=None,
    )
    with pytest.raises(compiler.BundleCompilationError, match="Unable to write output bundle"):
        compiler._compile_bundle(args)
    assert output.read_text(encoding="utf-8") == "EXISTING_BUNDLE_OK"
    assert [p for p in tmp_path.iterdir() if p.suffix == ".tmp"] == []


def test_compiler_rejects_eval_input_hidden_only_in_demo_context(
    tmp_path: Path,
) -> None:
    seed = json.loads(
        (_REPO_ROOT / "eval/datasets/bundle_seed_demos.json").read_text(
            encoding="utf-8"
        )
    )
    eval_row = json.loads(
        (_REPO_ROOT / "dashboard/testdata/cases.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()[0]
    )
    # Long unrelated original_idea dilutes combined idea+context Jaccard below 0.80.
    seed["demos"][0]["original_idea"] = (
        "Organiza una guía extensa de arquitectura distribuida para equipos "
        "de plataforma con métricas de latencia resiliencia y presupuestos de error"
    )
    seed["demos"][0]["context"] = eval_row["input"]
    source = tmp_path / "context-leak.json"
    source.write_text(json.dumps(seed, ensure_ascii=False), encoding="utf-8")
    output = tmp_path / "out.json"
    proc = _run_compiler("--source", source, "--output", output)
    assert proc.returncode == 2
    assert "overlap" in proc.stderr.lower()
    assert not output.exists()
