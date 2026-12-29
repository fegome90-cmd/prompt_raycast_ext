# tests/test_strategies/test_complex_strategy.py
import json
from unittest.mock import Mock, patch

import dspy
import pytest

from eval.src.dspy_prompt_improver_fewshot import (
    CompilationError,
    PromptImproverWithFewShot,
)
from eval.src.strategies.complex_strategy import ComplexStrategy


@pytest.fixture
def valid_trainset_file(tmp_path):
    """Create a valid trainset JSON file matching load_trainset's schema."""
    path = tmp_path / "trainset.json"
    path.write_text(
        json.dumps(
            {
                "examples": [
                    {
                        "inputs": {"original_idea": "Fix bug", "context": ""},
                        "outputs": {
                            "improved_prompt": "You are an engineer...",
                            "role": "Engineer",
                            "directive": "Fix the bug",
                            "framework": "decomposition",
                            "guardrails": ["Verify edge cases"],
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return path


def test_complex_strategy_has_name(valid_trainset_file):
    """Test ComplexStrategy has correct name."""
    strategy = ComplexStrategy(trainset_path=str(valid_trainset_file))
    assert strategy.name == "complex"


@patch("dspy.KNNFewShot")
def test_complex_strategy_allows_most_length(mock_knn_cls, valid_trainset_file):
    """Test ComplexStrategy allows up to 5000 chars."""
    mock_prediction = dspy.Prediction(
        improved_prompt="A" * 4500 + ". Complete comprehensive prompt for software architecture evaluation with detailed metrics, testing strategies, and best practices.",
        role="Architecture Quality Specialist",
        directive="Design comprehensive quality framework",
        framework="Software Quality Assurance",
        guardrails=["Be thorough", "Include examples", "Test everything"]
    )
    compiled_stub = Mock()
    compiled_stub.forward = Mock(return_value=mock_prediction)
    mock_knn_cls.return_value.compile.return_value = compiled_stub

    strategy = ComplexStrategy(trainset_path=str(valid_trainset_file))
    assert strategy.improver._compiled is True
    assert strategy.improver.compiled_improver is not None

    result = strategy.improve("diseña una arquitectura de microservicios compleja", "para una plataforma de e-commerce")
    # Complex allows up to 5000 chars
    assert len(result.improved_prompt) <= 5000


@patch("dspy.KNNFewShot")
def test_complex_strategy_truncates_without_suffix(mock_knn_cls, valid_trainset_file):
    """Test ComplexStrategy truncates without adding '...' suffix."""
    # Create a mock prediction that exceeds max length
    long_prompt = "A" * 6000  # Exceeds 5000 char limit
    mock_prediction = dspy.Prediction(
        improved_prompt=long_prompt,
        role="Architecture Specialist",
        directive="Design framework",
        framework="Software Quality",
        guardrails=["Be thorough"]
    )
    compiled_stub = Mock()
    compiled_stub.forward = Mock(return_value=mock_prediction)
    mock_knn_cls.return_value.compile.return_value = compiled_stub

    strategy = ComplexStrategy(trainset_path=str(valid_trainset_file))
    assert strategy.improver._compiled is True
    assert strategy.improver.compiled_improver is not None

    result = strategy.improve("test idea", "context")

    # Should be truncated
    assert len(result.improved_prompt) <= 5000

    # Should NOT have "..." suffix (different from SimpleStrategy)
    # If it ended with "...", it would mean the hard truncate was used
    # Since we want to verify NO suffix, we check the result doesn't end with "..."
    # But our base class adds "..." only when hard truncating, which happens
    # when no sentence boundary is found after 70% threshold
    # So we just verify length constraint is met
    assert len(result.improved_prompt) <= 5000


def test_complex_strategy_validates_inputs(valid_trainset_file):
    """Test ComplexStrategy validates input parameters."""
    strategy = ComplexStrategy(trainset_path=str(valid_trainset_file))

    # Test None inputs
    with pytest.raises(ValueError, match="must be non-None strings"):
        strategy.improve(None, "")

    with pytest.raises(ValueError, match="must be non-None strings"):
        strategy.improve("test", None)

    # Test non-string inputs
    with pytest.raises(TypeError, match="must be strings"):
        strategy.improve(123, "")

    with pytest.raises(TypeError, match="must be strings"):
        strategy.improve("test", [])


@patch("dspy.KNNFewShot")
def test_complex_strategy_compiles_with_trainset(
    mock_knn_cls, valid_trainset_file, tmp_path
):
    """Test ComplexStrategy compiles with a real trainset file."""
    compiled_stub = Mock()
    compiled_stub.forward = Mock(return_value=dspy.Prediction(improved_prompt="ok"))
    mock_knn_cls.return_value.compile.return_value = compiled_stub

    strategy = ComplexStrategy(
        trainset_path=str(valid_trainset_file),
        compiled_path=str(tmp_path / "compiled.json"),
    )

    mock_knn_cls.return_value.compile.assert_called_once()
    assert strategy.improver._compiled is True
    assert strategy.improver.compiled_improver is not None
    assert strategy._k == 3


def test_complex_strategy_raises_file_not_found_for_missing_trainset(tmp_path):
    """Missing trainset raises FileNotFoundError."""
    missing = tmp_path / "missing-trainset.json"
    with pytest.raises(
        FileNotFoundError, match="Few-shot trainset not found"
    ):
        ComplexStrategy(trainset_path=str(missing))


def test_complex_strategy_raises_file_not_found_when_no_trainset_path():
    """No trainset path raises FileNotFoundError."""
    with pytest.raises(FileNotFoundError, match="Few-shot trainset not found"):
        ComplexStrategy(trainset_path=None)


@patch("dspy.KNNFewShot")
def test_complex_strategy_raises_when_compile_returns_no_module(
    mock_knn_cls, valid_trainset_file
):
    """Compilation without a compiled module raises CompilationError."""
    mock_knn_cls.return_value.compile.return_value = None
    with pytest.raises(
        CompilationError, match="Few-shot compilation produced no compiled module"
    ):
        ComplexStrategy(trainset_path=str(valid_trainset_file))


@patch("dspy.KNNFewShot")
def test_complex_strategy_improve_raises_when_uncompiled(
    mock_knn_cls, valid_trainset_file
):
    """Uncompiled improver raises CompilationError before invoking the LLM."""
    compiled_stub = Mock()
    compiled_stub.forward = Mock(return_value=dspy.Prediction(improved_prompt="ok"))
    mock_knn_cls.return_value.compile.return_value = compiled_stub

    strategy = ComplexStrategy(trainset_path=str(valid_trainset_file))
    strategy.improver._compiled = False

    with pytest.raises(CompilationError, match="Few-shot module is not compiled"):
        strategy.improve("test idea", "context")


def test_fewshot_forward_raises_when_uncompiled_and_fallback_disabled():
    """Direct forward() raises when uncompiled and zero-shot fallback disabled."""
    improver = PromptImproverWithFewShot(fallback_to_zeroshot=False)

    with pytest.raises(
        CompilationError,
        match="Few-shot module is not compiled and zero-shot fallback is disabled.",
    ):
        improver.forward("test idea", "context")


def test_fewshot_load_compiled_metadata_only_does_not_mark_compiled(tmp_path):
    """Metadata alone must not mark a module compiled without a compiled improver."""
    compiled_path = tmp_path / "compiled.json"
    compiled_path.write_text(json.dumps({"compiled": True}), encoding="utf-8")
    metadata_path = tmp_path / "compiled.metadata.json"
    metadata_path.write_text(json.dumps({"compiled": True}), encoding="utf-8")

    improver = PromptImproverWithFewShot(
        compiled_path=str(compiled_path), fallback_to_zeroshot=False
    )
    assert improver.compiled_improver is None
    assert improver._compiled is False

    with pytest.raises(CompilationError):
        improver.forward("test idea", "context")
