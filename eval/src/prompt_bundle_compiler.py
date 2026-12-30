"""Offline deterministic prompt bundle compiler for Phase 3.

The compiler builds a hash-sealed ``PromptBundle`` from either the curated
bilingual seed or DSPy trainset/prediction records. It enforces an
unconditional lexical/token-Jaccard leakage guard against the canonical eval
datasets before any invalid DSPy row can be dropped.
"""

from __future__ import annotations

import os

os.environ["HEMDOV_DISABLE_DOTENV"] = "1"
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
os.environ["LITELLM_MODE"] = "PRODUCTION"
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

import argparse
import hashlib
import json
import re
import sys
import tempfile
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from hemdov.application.prompt_instructions import INSTRUCTION_VERSION
from hemdov.domain.entities.prompt_artifact import dspy_prediction_to_artifact
from hemdov.domain.errors import PromptBundleError
from hemdov.domain.errors.llm_exceptions import LLMIncompleteResponseError
from hemdov.domain.services import ComplexityAnalyzer, ComplexityLevel
from hemdov.domain.value_objects import (
    DEMO_ID_RE,
    PROMPT_BUNDLE_SCHEMA_VERSION,
    PromptBundle,
    PromptDemo,
)
from hemdov.infrastructure.llm.prompt_bundle_loader import MAX_BUNDLE_BYTES

_REPO_ROOT = Path(__file__).resolve().parents[2]

CANONICAL_EXCLUDE_EVAL_DATASETS = (
    _REPO_ROOT / "dashboard/testdata/cases.jsonl",
    _REPO_ROOT / "eval/datasets/complex_cases.jsonl",
)

COMPLEXITY_RANK = {
    ComplexityLevel.SIMPLE: 0,
    ComplexityLevel.MODERATE: 1,
    ComplexityLevel.COMPLEX: 2,
}

_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$")
_SEED_ALLOWED_KEYS = frozenset(
    {
        "demo_id",
        "declared_complexity",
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
)
_SEED_REQUIRED_KEYS = _SEED_ALLOWED_KEYS - {"reasoning", "confidence"}


class BundleCompilationError(RuntimeError):
    """Raised when offline bundle compilation fails closed."""


@dataclass(frozen=True, slots=True)
class _EvalVariant:
    norm: str
    tokens: frozenset[str]


@dataclass(frozen=True, slots=True)
class _Candidate:
    demo_id: str
    complexity: ComplexityLevel
    original_idea: str
    context: str
    improved_prompt: str
    role: str
    directive: str
    framework: str
    guardrails: tuple[str, ...]
    reasoning: str | None
    confidence: float | None
    digest: str
    source_index: int


def _normalize_text(text: str) -> str:
    """Normalize text for leakage comparison."""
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


def _load_eval_dataset(path: Path) -> list[dict[str, str]]:
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise BundleCompilationError(
            "Eval dataset is missing or unreadable"
        ) from None

    rows: list[dict[str, str]] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            parsed = json.loads(stripped)
        except (json.JSONDecodeError, ValueError, RecursionError):
            raise BundleCompilationError("Malformed JSONL in eval dataset") from None
        if not isinstance(parsed, dict):
            raise BundleCompilationError("Malformed JSONL row in eval dataset")
        raw_input = parsed.get("input")
        if not isinstance(raw_input, str) or not raw_input.strip():
            raise BundleCompilationError("Malformed JSONL row in eval dataset")
        if "context" in parsed:
            raw_context = parsed["context"]
            if not isinstance(raw_context, str):
                raise BundleCompilationError("Malformed JSONL row in eval dataset")
        else:
            raw_context = ""
        rows.append({"input": raw_input, "context": raw_context})

    if not rows:
        raise BundleCompilationError("Eval dataset is empty")
    return rows


def _collect_eval_variants(
    extra_exclude_paths: tuple[Path, ...],
) -> list[_EvalVariant]:
    paths = [*CANONICAL_EXCLUDE_EVAL_DATASETS, *extra_exclude_paths]
    variants: list[_EvalVariant] = []
    for path in paths:
        for row in _load_eval_dataset(Path(path)):
            raw_input = row["input"]
            raw_context = row["context"]
            for text in (raw_input, raw_context, f"{raw_input} {raw_context}"):
                norm = _normalize_text(text)
                if not norm:
                    continue
                variants.append(
                    _EvalVariant(norm=norm, tokens=frozenset(norm.split()))
                )
    return variants


def _check_leakage(
    idea: Any,
    context: Any,
    eval_variants: list[_EvalVariant],
) -> None:
    safe_idea = idea if isinstance(idea, str) else ""
    safe_context = context if isinstance(context, str) else ""
    if not safe_idea.strip() and not safe_context.strip():
        return
    for text in (safe_idea, safe_context, f"{safe_idea} {safe_context}"):
        norm = _normalize_text(text)
        if not norm:
            continue
        tokens = frozenset(norm.split())
        for variant in eval_variants:
            if norm == variant.norm:
                raise BundleCompilationError(
                    "Candidate overlaps eval dataset (exact normalized match)"
                )
            if len(tokens) >= 4 and len(variant.tokens) >= 4:
                union = len(tokens | variant.tokens)
                if union == 0:
                    continue
                intersection = len(tokens & variant.tokens)
                if intersection / union >= 0.80:
                    raise BundleCompilationError(
                        "Candidate overlaps eval dataset (token similarity)"
                    )


def _extract_idea_and_context(rec: Any) -> tuple[Any, Any]:
    if not isinstance(rec, Mapping):
        return None, None
    inputs = rec.get("inputs")
    outputs = rec.get("outputs")
    if isinstance(inputs, Mapping) and isinstance(outputs, Mapping):
        return inputs.get("original_idea"), inputs.get("context", "")
    if (
        isinstance(inputs, Mapping)
        and "original_idea" in inputs
        and "original_idea" not in rec
        and "idea" not in rec
    ):
        return inputs.get("original_idea"), inputs.get("context", "")
    return rec.get("original_idea", rec.get("idea")), rec.get("context", "")


def _digest_for(idea: str, context: str) -> str:
    norm_idea = _normalize_text(idea)
    norm_ctx = _normalize_text(context)
    return hashlib.sha256(
        f"{norm_idea}|{norm_ctx}".encode("utf-8")
    ).hexdigest()[:10]


def _candidate_from_demo(
    demo: PromptDemo,
    *,
    digest: str,
    source_index: int,
) -> _Candidate:
    return _Candidate(
        demo_id=demo.demo_id,
        complexity=demo.complexity,
        original_idea=demo.original_idea,
        context=demo.context,
        improved_prompt=demo.improved_prompt,
        role=demo.role,
        directive=demo.directive,
        framework=demo.framework,
        guardrails=demo.guardrails,
        reasoning=demo.reasoning,
        confidence=demo.confidence,
        digest=digest,
        source_index=source_index,
    )


def _build_seed_candidate(
    row: Mapping[str, Any],
    *,
    source_index: int,
    analyzer: ComplexityAnalyzer,
) -> _Candidate:
    keys = set(row.keys())
    if not _SEED_REQUIRED_KEYS.issubset(keys) or (keys - _SEED_ALLOWED_KEYS):
        raise BundleCompilationError("Invalid curated seed demo row")
    demo_id = row["demo_id"]
    if not isinstance(demo_id, str):
        raise BundleCompilationError("Invalid curated seed demo row")
    declared_complexity = row["declared_complexity"]
    if not isinstance(declared_complexity, str):
        raise BundleCompilationError("Invalid curated seed declared_complexity")
    idea = row["original_idea"]
    context = row["context"]
    if not isinstance(idea, str) or not idea.strip():
        raise BundleCompilationError("Invalid curated seed demo row")
    if not isinstance(context, str):
        raise BundleCompilationError("Invalid curated seed demo row")
    tier = analyzer.analyze(idea, context)
    if tier.value != declared_complexity:
        raise BundleCompilationError("Curated seed declared_complexity mismatch")
    digest = _digest_for(idea, context)
    try:
        demo = PromptDemo(
            demo_id=demo_id,
            complexity=tier,
            original_idea=idea,
            context=context,
            improved_prompt=row["improved_prompt"],
            role=row["role"],
            directive=row["directive"],
            framework=row["framework"],
            guardrails=row["guardrails"],
            reasoning=row.get("reasoning"),
            confidence=row.get("confidence"),
        )
    except (PromptBundleError, TypeError, ValueError):
        raise BundleCompilationError("Invalid curated seed demo row") from None
    return _candidate_from_demo(
        demo, digest=digest, source_index=source_index
    )


def _parse_dspy_record(
    rec: Any,
    *,
    source_index: int,
    analyzer: ComplexityAnalyzer,
) -> _Candidate | None:
    if not isinstance(rec, Mapping):
        return None
    inputs = rec.get("inputs")
    outputs = rec.get("outputs")
    if isinstance(inputs, Mapping) and isinstance(outputs, Mapping):
        idea = inputs.get("original_idea")
        context = inputs.get("context", "")
        artifact_mapping: Mapping[str, Any] = outputs
    else:
        idea = rec.get("original_idea", rec.get("idea"))
        context = rec.get("context", "")
        artifact_mapping = rec

    if not isinstance(idea, str) or not idea.strip():
        return None
    if not isinstance(context, str):
        return None
    if not isinstance(artifact_mapping, Mapping):
        return None
    try:
        artifact = dspy_prediction_to_artifact(artifact_mapping).artifact
    except (LLMIncompleteResponseError, TypeError, ValueError):
        return None
    try:
        tier = analyzer.analyze(idea, context)
    except (TypeError, ValueError):
        return None

    norm_idea = _normalize_text(idea)
    norm_ctx = _normalize_text(context)
    digest = hashlib.sha256(
        f"{norm_idea}|{norm_ctx}".encode("utf-8")
    ).hexdigest()[:10]

    raw_meta = rec.get("metadata")
    meta = raw_meta if isinstance(raw_meta, Mapping) else {}
    raw_case_id = meta.get("case_id")
    if not isinstance(raw_case_id, str) or not raw_case_id.strip():
        top_case_id = rec.get("case_id")
        raw_case_id = top_case_id if isinstance(top_case_id, str) else ""
    sanitized = re.sub(r"[^a-z0-9_-]+", "-", raw_case_id.strip().lower())
    sanitized = re.sub(r"-{2,}", "-", sanitized).strip("-_")[:64]
    candidate_id = (
        sanitized if DEMO_ID_RE.fullmatch(sanitized) else f"{tier.value}-{digest}"
    )

    try:
        demo = PromptDemo(
            demo_id=candidate_id,
            complexity=tier,
            original_idea=idea,
            context=context,
            improved_prompt=artifact.improved_prompt,
            role=artifact.role,
            directive=artifact.directive,
            framework=artifact.framework,
            guardrails=artifact.guardrails,
            reasoning=artifact.reasoning,
            confidence=artifact.confidence,
        )
    except (PromptBundleError, TypeError, ValueError):
        return None
    return _candidate_from_demo(
        demo, digest=digest, source_index=source_index
    )


def _source_dataset_for(source_path: Path) -> str:
    resolved = source_path.resolve()
    try:
        relative = resolved.relative_to(_REPO_ROOT.resolve())
    except ValueError:
        return resolved.name
    return relative.as_posix()


def _validate_created_at(raw: Any) -> str:
    if not isinstance(raw, str) or not _ISO_UTC_RE.fullmatch(raw):
        raise BundleCompilationError(
            "created_at must be an ISO-8601 UTC timestamp ending in Z"
        )
    try:
        parsed = datetime.fromisoformat(raw[:-1] + "+00:00")
    except ValueError:
        raise BundleCompilationError(
            "created_at must be an ISO-8601 UTC timestamp ending in Z"
        ) from None
    if parsed.utcoffset() != timedelta(0):
        raise BundleCompilationError(
            "created_at must be an ISO-8601 UTC timestamp ending in Z"
        )
    return raw


def _parse_source_json(source_path: Path) -> Any:
    try:
        raw_text = source_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise BundleCompilationError("Source file is missing or unreadable") from None
    try:
        return json.loads(raw_text)
    except (json.JSONDecodeError, ValueError, RecursionError):
        raise BundleCompilationError("Source file is not valid JSON") from None


def _collect_seed_candidates(
    seed: Mapping[str, Any],
    eval_variants: list[_EvalVariant],
    analyzer: ComplexityAnalyzer,
) -> tuple[str, Any, list[_Candidate]]:
    if seed.get("schema_version") != PROMPT_BUNDLE_SCHEMA_VERSION:
        raise BundleCompilationError("Unsupported curated seed schema_version")
    source_name = seed.get("source_name")
    if not isinstance(source_name, str) or not source_name.strip():
        raise BundleCompilationError("Curated seed source_name is invalid")
    raw_demos = seed.get("demos")
    if not isinstance(raw_demos, list):
        raise BundleCompilationError("Curated seed demos must be a list")

    candidates: list[_Candidate] = []
    for source_index, row in enumerate(raw_demos):
        if not isinstance(row, Mapping):
            raise BundleCompilationError("Invalid curated seed demo row")
        _check_leakage(row.get("original_idea"), row.get("context", ""), eval_variants)
        candidates.append(
            _build_seed_candidate(
                row,
                source_index=source_index,
                analyzer=analyzer,
            )
        )
    return source_name, seed.get("created_at"), candidates


def _collect_dspy_candidates(
    records: list[Any],
    eval_variants: list[_EvalVariant],
    analyzer: ComplexityAnalyzer,
) -> list[_Candidate]:
    candidates: list[_Candidate] = []
    for source_index, rec in enumerate(records):
        idea, context = _extract_idea_and_context(rec)
        _check_leakage(idea, context, eval_variants)
        candidate = _parse_dspy_record(
            rec, source_index=source_index, analyzer=analyzer
        )
        if candidate is not None:
            candidates.append(candidate)
    return candidates


def _dedupe_candidates(candidates: list[_Candidate]) -> list[_Candidate]:
    best: dict[tuple[str, str], _Candidate] = {}
    for candidate in candidates:
        key = (
            _normalize_text(candidate.original_idea),
            _normalize_text(candidate.context),
        )
        existing = best.get(key)
        if existing is None or (
            candidate.demo_id,
            candidate.source_index,
        ) < (existing.demo_id, existing.source_index):
            best[key] = candidate
    return list(best.values())


def _resolve_collisions(candidates: list[_Candidate]) -> list[_Candidate]:
    used_ids: set[str] = set()
    resolved: list[_Candidate] = []
    for candidate in candidates:
        candidate_id = candidate.demo_id
        if candidate_id in used_ids:
            candidate_id = (
                f"{candidate_id[:53].rstrip('-_')}-{candidate.digest}"
            )
        if candidate_id in used_ids or not DEMO_ID_RE.fullmatch(candidate_id):
            raise BundleCompilationError(
                "demo_id collision could not be resolved deterministically"
            )
        used_ids.add(candidate_id)
        resolved.append(replace(candidate, demo_id=candidate_id))
    return resolved


def _select_demos(
    candidates: list[_Candidate],
    *,
    max_per_tier: int,
    min_per_tier: int,
) -> tuple[_Candidate, ...]:
    deduped = _dedupe_candidates(candidates)
    deduped.sort(
        key=lambda item: (
            COMPLEXITY_RANK[item.complexity],
            item.demo_id,
            item.digest,
            item.source_index,
        )
    )
    resolved = _resolve_collisions(deduped)

    by_tier: dict[ComplexityLevel, list[_Candidate]] = {
        level: [] for level in COMPLEXITY_RANK
    }
    for candidate in resolved:
        by_tier[candidate.complexity].append(candidate)

    selected: list[_Candidate] = []
    for level in (
        ComplexityLevel.SIMPLE,
        ComplexityLevel.MODERATE,
        ComplexityLevel.COMPLEX,
    ):
        tier_items = by_tier[level][:max_per_tier]
        if len(tier_items) < min_per_tier:
            raise BundleCompilationError(
                "Insufficient demos for required complexity tier"
            )
        selected.extend(tier_items)
    return tuple(selected)


def _compile_bundle(args: argparse.Namespace) -> tuple[PromptBundle, str]:
    if not (1 <= args.max_per_tier <= 10):
        raise BundleCompilationError("--max-per-tier must be between 1 and 10")
    if args.min_per_tier < 1 or args.min_per_tier > args.max_per_tier:
        raise BundleCompilationError(
            "--min-per-tier must be >= 1 and <= --max-per-tier"
        )

    extra_paths = tuple(Path(p) for p in (args.extra_exclude_eval_datasets or ()))
    eval_variants = _collect_eval_variants(extra_paths)

    source_path = Path(args.source)
    data = _parse_source_json(source_path)
    analyzer = ComplexityAnalyzer()

    if isinstance(data, list):
        source_dataset = _source_dataset_for(source_path)
        created_at_raw: Any = None
        candidates = _collect_dspy_candidates(data, eval_variants, analyzer)
    elif isinstance(data, Mapping):
        if "demos" in data:
            source_dataset, created_at_raw, candidates = (
                _collect_seed_candidates(data, eval_variants, analyzer)
            )
        elif "examples" in data and isinstance(data.get("examples"), list):
            source_dataset = _source_dataset_for(source_path)
            created_at_raw = data.get("created_at")
            candidates = _collect_dspy_candidates(
                data["examples"], eval_variants, analyzer
            )
        else:
            raise BundleCompilationError("Unsupported source document format")
    else:
        raise BundleCompilationError("Unsupported source document format")

    created_at = (
        args.created_at if args.created_at is not None else created_at_raw
    )
    if created_at is None:
        raise BundleCompilationError(
            "--created-at is required when source has no created_at"
        )
    created_at = _validate_created_at(created_at)

    selected = _select_demos(
        candidates,
        max_per_tier=args.max_per_tier,
        min_per_tier=args.min_per_tier,
    )

    try:
        demos = tuple(
            PromptDemo(
                demo_id=candidate.demo_id,
                complexity=candidate.complexity,
                original_idea=candidate.original_idea,
                context=candidate.context,
                improved_prompt=candidate.improved_prompt,
                role=candidate.role,
                directive=candidate.directive,
                framework=candidate.framework,
                guardrails=candidate.guardrails,
                reasoning=candidate.reasoning,
                confidence=candidate.confidence,
            )
            for candidate in selected
        )
        content_sha256 = PromptBundle.compute_content_sha256(
            schema_version=PROMPT_BUNDLE_SCHEMA_VERSION,
            bundle_id=args.bundle_id,
            instruction_version=INSTRUCTION_VERSION,
            source_dataset=source_dataset,
            created_at=created_at,
            demos=demos,
        )
        bundle = PromptBundle(
            schema_version=PROMPT_BUNDLE_SCHEMA_VERSION,
            bundle_id=args.bundle_id,
            instruction_version=INSTRUCTION_VERSION,
            source_dataset=source_dataset,
            created_at=created_at,
            demos=demos,
            content_sha256=content_sha256,
        )
    except PromptBundleError as exc:
        raise BundleCompilationError(str(exc)) from None
    except UnicodeEncodeError:
        raise BundleCompilationError(
            "Prompt bundle contains unencodable UTF-8 characters"
        ) from None

    output_path = Path(args.output)
    serialized = json.dumps(
        bundle.to_dict(),
        indent=2,
        sort_keys=True,
        ensure_ascii=False,
    ) + "\n"
    try:
        serialized_bytes = serialized.encode("utf-8")
    except UnicodeEncodeError:
        raise BundleCompilationError(
            "Prompt bundle contains unencodable UTF-8 characters"
        ) from None
    if len(serialized_bytes) > MAX_BUNDLE_BYTES:
        raise BundleCompilationError(
            "Serialized prompt bundle exceeds maximum size"
        )

    tmp_path: Path | None = None
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=output_path.parent,
            prefix=f".{output_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(serialized_bytes)
            tmp_file.flush()
        os.replace(tmp_path, output_path)
        tmp_path = None
    except OSError:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise BundleCompilationError("Unable to write output bundle") from None

    file_sha256 = hashlib.sha256(serialized_bytes).hexdigest()
    return bundle, file_sha256


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compile a deterministic hash-sealed PromptBundle offline."
    )
    parser.add_argument(
        "--source",
        default=str(_REPO_ROOT / "eval/datasets/bundle_seed_demos.json"),
    )
    parser.add_argument(
        "--output",
        default=str(_REPO_ROOT / "models/prompt_bundle_v1.json"),
    )
    parser.add_argument(
        "--bundle-id",
        default="prompt-bundle-v1",
    )
    parser.add_argument(
        "--max-per-tier",
        type=int,
        default=3,
    )
    parser.add_argument(
        "--min-per-tier",
        type=int,
        default=1,
    )
    parser.add_argument(
        "--extra-exclude-eval-datasets",
        nargs="+",
        action="extend",
        default=[],
    )
    parser.add_argument(
        "--created-at",
        default=None,
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        bundle, file_sha256 = _compile_bundle(args)
    except BundleCompilationError as exc:
        print(f"Bundle compilation failed: {exc}", file=sys.stderr)
        return 2
    except PromptBundleError as exc:
        print(f"Bundle compilation failed: {exc}", file=sys.stderr)
        return 2
    print(f"content_sha256: {bundle.content_sha256}")
    print(f"file_sha256: {file_sha256}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
