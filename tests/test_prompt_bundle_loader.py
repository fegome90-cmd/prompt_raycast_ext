"""Unit tests for the hardened prompt bundle loader."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

import hemdov.infrastructure.llm.prompt_bundle_loader as loader_module
from hemdov.domain.errors import PromptBundleError
from hemdov.domain.value_objects import (
    PROMPT_BUNDLE_SCHEMA_VERSION,
    SHA256_HEX_RE,
    PromptBundle,
    PromptDemo,
)
from hemdov.infrastructure.config import Settings
from hemdov.infrastructure.llm.prompt_bundle_loader import (
    MAX_BUNDLE_BYTES,
    LoadedPromptBundle,
    load_prompt_bundle,
)

_SENTINEL = "SUPER_SECRET_SENTINEL_VALUE"


def _demo_dict(
    demo_id: str, complexity: str, **overrides: Any
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "demo_id": demo_id,
        "complexity": complexity,
        "original_idea": f"original idea for {demo_id}",
        "context": "",
        "improved_prompt": "Act as an architect and produce a structured prompt.",
        "role": "Architect",
        "directive": "Design a cache",
        "framework": "decomposition",
        "guardrails": ["be concise", "stay factual", "ask for context"],
        "reasoning": "because",
        "confidence": 0.85,
    }
    data.update(overrides)
    return data


def _bundle_dict(
    *,
    instruction_version: str = "direct-v1",
    bundle_id: str = "bundle.v1",
    demos: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if demos is None:
        demos = [
            _demo_dict("simple-1", "simple"),
            _demo_dict("moderate-1", "moderate", context="  extra context  "),
            _demo_dict(
                "complex-1",
                "complex",
                improved_prompt=f"Complex prompt {_SENTINEL}",
            ),
        ]
    demo_objects = tuple(PromptDemo.from_dict(item) for item in demos)
    sha = PromptBundle.compute_content_sha256(
        schema_version=PROMPT_BUNDLE_SCHEMA_VERSION,
        bundle_id=bundle_id,
        instruction_version=instruction_version,
        source_dataset="eval/datasets/bundle_seed_demos.json",
        created_at="2026-12-30T00:00:00Z",
        demos=demo_objects,
    )
    return {
        "schema_version": PROMPT_BUNDLE_SCHEMA_VERSION,
        "bundle_id": bundle_id,
        "instruction_version": instruction_version,
        "source_dataset": "eval/datasets/bundle_seed_demos.json",
        "created_at": "2026-12-30T00:00:00Z",
        "demos": [demo.to_canonical_dict() for demo in demo_objects],
        "content_sha256": sha,
    }


def _write_json(path: Path, data: Any) -> tuple[Path, str]:
    path.write_text(json.dumps(data), encoding="utf-8")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    return path, sha


def _settings(
    *,
    path: str | None = None,
    sha: str | None = None,
) -> Settings:
    return Settings(
        PROMPT_BUNDLE_PATH=path,
        PROMPT_BUNDLE_SHA256=sha,
        _env_file=None,
    )


@pytest.mark.parametrize("raw_path", [None, "", "   ", "\n\t"])
def test_unset_path_returns_none(raw_path):
    assert load_prompt_bundle(_settings(path=raw_path)) is None


@pytest.mark.parametrize("raw_path", [None, "", "   "])
def test_orphan_sha_raises_when_path_absent(raw_path):
    with pytest.raises(
        PromptBundleError,
        match="PROMPT_BUNDLE_SHA256 cannot be set without PROMPT_BUNDLE_PATH",
    ):
        load_prompt_bundle(_settings(path=raw_path, sha="a" * 64))


@pytest.mark.parametrize(
    "bad_sha",
    [
        "abc",
        "a" * 63,
        "a" * 65,
        "g" * 64,
        "A" * 64 + "\n\n" + "B",
        "a" * 32 + "\n" + "a" * 32,
    ],
)
def test_invalid_sha_format_rejected(tmp_path, bad_sha):
    path, _ = _write_json(tmp_path / "bundle.json", _bundle_dict())
    with pytest.raises(
        PromptBundleError,
        match="PROMPT_BUNDLE_SHA256 must be a 64-character hex SHA-256 digest",
    ):
        load_prompt_bundle(_settings(path=str(path), sha=bad_sha))


def test_sha_regex_fullmatch_rejects_trailing_newline():
    valid = "a" * 64
    assert SHA256_HEX_RE.fullmatch(valid)
    assert SHA256_HEX_RE.fullmatch(valid + "\n") is None
    assert SHA256_HEX_RE.fullmatch(" " + valid) is None


def test_repo_relative_path_resolution(tmp_path, monkeypatch):
    bundle_dir = tmp_path / "models"
    bundle_dir.mkdir()
    path, sha = _write_json(bundle_dir / "bundle.json", _bundle_dict())
    monkeypatch.setattr(loader_module, "_REPO_ROOT", tmp_path)

    loaded = load_prompt_bundle(
        _settings(path="models/bundle.json", sha=sha)
    )

    assert loaded is not None
    assert loaded.bundle.bundle_id == "bundle.v1"
    assert loaded.file_sha256 == sha
    assert path.exists()


def test_absolute_path_resolution_ignores_repo_root(tmp_path, monkeypatch):
    other_root = tmp_path / "other-root"
    other_root.mkdir()
    monkeypatch.setattr(loader_module, "_REPO_ROOT", other_root)
    path, sha = _write_json(tmp_path / "absolute-bundle.json", _bundle_dict())

    loaded = load_prompt_bundle(_settings(path=str(path), sha=sha))

    assert loaded is not None
    assert loaded.bundle.bundle_id == "bundle.v1"


def test_symlink_rejected_without_echoing_contents(tmp_path):
    target, sha = _write_json(tmp_path / "real.json", _bundle_dict())
    link = tmp_path / "link.json"
    link.symlink_to(target)

    with pytest.raises(PromptBundleError) as exc_info:
        load_prompt_bundle(_settings(path=str(link), sha=sha))

    assert _SENTINEL not in str(exc_info.value)


def test_directory_rejected_as_non_regular_file(tmp_path):
    with pytest.raises(
        PromptBundleError, match="PROMPT_BUNDLE_PATH must be a regular file"
    ):
        load_prompt_bundle(_settings(path=str(tmp_path)))


def test_missing_file_is_sanitized(tmp_path):
    missing = tmp_path / f"{_SENTINEL}.json"
    with pytest.raises(PromptBundleError) as exc_info:
        load_prompt_bundle(_settings(path=str(missing)))

    message = str(exc_info.value)
    assert _SENTINEL not in message
    assert str(missing) not in message


def test_permission_error_is_sanitized(tmp_path, monkeypatch):
    def _deny(*args, **kwargs):
        raise PermissionError(f"denied {_SENTINEL}")

    monkeypatch.setattr(loader_module.os, "open", _deny)
    with pytest.raises(PromptBundleError) as exc_info:
        load_prompt_bundle(_settings(path=str(tmp_path / "bundle.json")))

    assert _SENTINEL not in str(exc_info.value)


def test_bundle_exceeding_max_size_rejected(tmp_path):
    path = tmp_path / "huge.json"
    path.write_bytes(b"x" * (MAX_BUNDLE_BYTES + 1))

    with pytest.raises(PromptBundleError, match="Prompt bundle exceeds maximum size"):
        load_prompt_bundle(_settings(path=str(path)))


def test_bundle_at_max_size_passes_size_cap_check(tmp_path):
    path = tmp_path / "max.json"
    data = b" " * MAX_BUNDLE_BYTES
    path.write_bytes(data)

    # Passes the size cap, then fails JSON parsing (not size rejection).
    with pytest.raises(PromptBundleError) as exc_info:
        load_prompt_bundle(_settings(path=str(path)))

    assert "exceeds maximum size" not in str(exc_info.value)


def test_duplicate_top_level_json_key_rejected(tmp_path):
    bundle_json = json.dumps(_bundle_dict())
    duplicated = bundle_json[:-1] + ',"schema_version":"1.0"}'
    path = tmp_path / "dup-top.json"
    path.write_text(duplicated, encoding="utf-8")

    with pytest.raises(
        PromptBundleError, match="Duplicate JSON key in prompt bundle"
    ):
        load_prompt_bundle(_settings(path=str(path)))


def test_duplicate_nested_json_key_rejected(tmp_path):
    bundle_json = json.dumps(_bundle_dict())
    needle = '"demo_id": "simple-1"'
    assert needle in bundle_json
    duplicated = bundle_json.replace(
        needle, '"demo_id": "simple-1", "demo_id": "simple-1"', 1
    )
    path = tmp_path / "dup-nested.json"
    path.write_text(duplicated, encoding="utf-8")

    with pytest.raises(
        PromptBundleError, match="Duplicate JSON key in prompt bundle"
    ):
        load_prompt_bundle(_settings(path=str(path)))


def test_reject_duplicate_keys_helper_rejects_duplicates():
    with pytest.raises(
        PromptBundleError, match="Duplicate JSON key in prompt bundle"
    ):
        loader_module._reject_duplicate_keys([("a", 1), ("a", 2)])
    assert loader_module._reject_duplicate_keys([("a", 1), ("b", 2)]) == {
        "a": 1,
        "b": 2,
    }


def test_sha256_mismatch_rejected(tmp_path):
    path, _ = _write_json(tmp_path / "bundle.json", _bundle_dict())
    wrong_sha = "0" * 64

    with pytest.raises(PromptBundleError, match="PROMPT_BUNDLE_SHA256 mismatch"):
        load_prompt_bundle(_settings(path=str(path), sha=wrong_sha))


def test_invalid_utf8_is_sanitized(tmp_path):
    path = tmp_path / "bad-utf8.json"
    path.write_bytes(b"\xff\xfe" + _SENTINEL.encode("utf-8"))

    with pytest.raises(PromptBundleError) as exc_info:
        load_prompt_bundle(_settings(path=str(path)))

    assert _SENTINEL not in str(exc_info.value)


def test_malformed_json_is_sanitized(tmp_path):
    path = tmp_path / "malformed.json"
    path.write_text('{"broken": "' + _SENTINEL, encoding="utf-8")

    with pytest.raises(PromptBundleError) as exc_info:
        load_prompt_bundle(_settings(path=str(path)))

    assert _SENTINEL not in str(exc_info.value)


@pytest.mark.parametrize(
    "payload",
    [
        {"not": "a bundle"},
        _bundle_dict(bundle_id=_SENTINEL),
        [_SENTINEL],
    ],
)
def test_schema_violation_is_sanitized(tmp_path, payload):
    path, _ = _write_json(tmp_path / "schema.json", payload)

    with pytest.raises(PromptBundleError) as exc_info:
        load_prompt_bundle(_settings(path=str(path)))

    assert _SENTINEL not in str(exc_info.value)


def test_wrong_expected_instruction_version_rejected(tmp_path):
    path, sha = _write_json(tmp_path / "bundle.json", _bundle_dict())

    with pytest.raises(
        PromptBundleError, match="PromptBundle instruction_version mismatch"
    ):
        load_prompt_bundle(
            _settings(path=str(path), sha=sha),
            expected_instruction_version="direct-v2",
        )


def test_expected_instruction_version_mismatch_message_is_sanitized(tmp_path):
    path, _ = _write_json(
        tmp_path / "bundle.json",
        _bundle_dict(instruction_version=_SENTINEL),
    )

    with pytest.raises(PromptBundleError) as exc_info:
        load_prompt_bundle(
            _settings(path=str(path)),
            expected_instruction_version="direct-v1",
        )

    assert _SENTINEL not in str(exc_info.value)


def test_valid_load_returns_loaded_prompt_bundle(tmp_path):
    data = _bundle_dict()
    path, sha = _write_json(tmp_path / "bundle.json", data)

    loaded = load_prompt_bundle(
        _settings(path=str(path), sha=f"  {sha.upper()}  "),
        expected_instruction_version="direct-v1",
    )

    assert isinstance(loaded, LoadedPromptBundle)
    assert isinstance(loaded.bundle, PromptBundle)
    assert loaded.bundle.bundle_id == "bundle.v1"
    assert loaded.bundle.instruction_version == "direct-v1"
    assert loaded.file_sha256 == sha
    assert loaded.file_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert loaded.bundle.to_dict() == data


def test_valid_load_without_sha_pin_allowed(tmp_path):
    path, sha = _write_json(tmp_path / "bundle.json", _bundle_dict())

    loaded = load_prompt_bundle(_settings(path=str(path)))

    assert loaded is not None
    assert loaded.file_sha256 == sha


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="mkfifo unavailable")
def test_fifo_path_rejected_without_blocking(tmp_path):
    fifo_path = tmp_path / "bundle.fifo"
    os.mkfifo(fifo_path)

    with pytest.raises(PromptBundleError, match="must be a regular file"):
        load_prompt_bundle(_settings(path=str(fifo_path)))


def test_huge_json_integer_normalized_to_prompt_bundle_error(tmp_path):
    path = tmp_path / "huge-int.json"
    path.write_text('{"x":' + ("9" * 5000) + "}", encoding="utf-8")

    with pytest.raises(PromptBundleError, match="not valid JSON"):
        load_prompt_bundle(_settings(path=str(path)))
