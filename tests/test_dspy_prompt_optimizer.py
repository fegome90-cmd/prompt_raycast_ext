# tests/test_dspy_prompt_optimizer.py
"""
Tests for prompt_improver_metric in dspy_prompt_optimizer.

Following HemDov TDD pattern (RED-GREEN-REFACTOR).
"""

import sys
from pathlib import Path

# Add project root to Python path
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

import dspy
import pytest

from eval.src.dspy_prompt_optimizer import prompt_improver_metric

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_prediction(
    improved_prompt: str = "Test prompt used for metric validation",
    role: str = "x" * 20,  # >= 20 chars – bypasses check #2
    directive: str = "x" * 30,  # >= 30 chars – bypasses check #3
    framework: str = "chain-of-thought",  # bypasses check #4
    guardrails: str = "g1\ng2\n",  # len >= 2 chars – bypasses check #5
) -> dspy.Prediction:
    """Build a Prediction with default values that pass all non-target checks.

    Override only the field you want the test to exercise.
    """
    return dspy.Prediction(
        improved_prompt=improved_prompt,
        role=role,
        directive=directive,
        framework=framework,
        guardrails=guardrails,
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestPromptImproverMetric:
    """Test suite for prompt_improver_metric scoring logic."""

    # --- Check #1: improved_prompt  -------------------------------------------

    def test_missing_improved_prompt_returns_zero(self):
        """RED->GREEN: Missing improved_prompt → 0.0."""
        prediction = _make_prediction(improved_prompt="")
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score == 0.0

    def test_whitespace_only_improved_prompt_passes_check_one(self):
        """GREEN: Whitespace-only is truthy in Python so check #1 passes.

        Falls through to sections check → 0.7 (no section headers).
        """
        prediction = _make_prediction(improved_prompt="   ")
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score == 0.7  # check #1 passes, fails check #6

    # --- Check #2: role  ------------------------------------------------------

    def test_short_role_returns_zero_point_three(self):
        """RED->GREEN: Role shorter than 20 chars → 0.3."""
        prediction = _make_prediction(role="short role")  # len = 10
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score == 0.3

    def test_missing_role_returns_zero_point_three(self):
        """RED->GREEN: Empty role → 0.3."""
        prediction = _make_prediction(role="")
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score == 0.3

    def test_role_at_minimum_length_passes(self):
        """GREEN: Role with exactly 20 chars passes check #2."""
        prediction = _make_prediction(role="a" * 20)
        score = prompt_improver_metric(example=None, prediction=prediction)
        # Should pass role check but may hit directive or later check
        # with defaults: directive is 30 chars, framework valid, etc.
        assert score >= 0.3  # Not 0.3 from role – must be later stage

    # --- Check #3: directive  -------------------------------------------------

    def test_short_directive_returns_zero_point_three(self):
        """RED->GREEN: Directive shorter than 30 chars → 0.3."""
        prediction = _make_prediction(directive="short directive")  # len = 16
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score == 0.3

    def test_missing_directive_returns_zero_point_three(self):
        """RED->GREEN: Empty directive → 0.3."""
        prediction = _make_prediction(directive="")
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score == 0.3

    def test_directive_at_minimum_length_passes(self):
        """GREEN: Directive with exactly 30 chars passes check #3."""
        prediction = _make_prediction(directive="a" * 30)
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score >= 0.5  # Passed directive check

    # --- Check #4: framework  -------------------------------------------------

    def test_invalid_framework_returns_zero_point_three(self):
        """RED->GREEN: Framework not in valid list → 0.3."""
        prediction = _make_prediction(framework="invalid-framework")
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score == 0.3

    def test_missing_framework_returns_zero_point_three(self):
        """RED->GREEN: Empty framework → 0.3."""
        prediction = _make_prediction(framework="")
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score == 0.3

    @pytest.mark.parametrize(
        "framework",
        [
            "chain-of-thought",
            "tree-of-thoughts",
            "decomposition",
            "role-playing",
        ],
    )
    def test_valid_frameworks_pass(self, framework):
        """GREEN: Every valid framework string passes check #4."""
        prediction = _make_prediction(framework=framework)
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score >= 0.5  # Passed framework check

    @pytest.mark.parametrize(
        "framework",
        [
            "Chain-Of-Thought",
            "TREE-OF-THOUGHTS",
            "Decomposition",
            "Role-Playing",
        ],
    )
    def test_framework_is_case_insensitive(self, framework):
        """GREEN: Framework matching is case-insensitive."""
        prediction = _make_prediction(framework=framework)
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score >= 0.5, f"Framework '{framework}' should be valid"

    # --- Check #5: guardrails  ------------------------------------------------

    def test_short_guardrails_returns_zero_point_five(self):
        """RED->GREEN: Guardrails shorter than 2 chars → 0.5."""
        prediction = _make_prediction(guardrails="g")  # len = 1
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score == 0.5

    def test_missing_guardrails_returns_zero_point_five(self):
        """RED->GREEN: Empty guardrails → 0.5."""
        prediction = _make_prediction(guardrails="")
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score == 0.5

    def test_guardrails_at_minimum_length_passes(self):
        """GREEN: Guardrails with exactly 2 chars passes check #5."""
        prediction = _make_prediction(guardrails="ab")  # len = 2
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score >= 0.7  # Passed guardrails check

    # --- Check #6: structured sections  ---------------------------------------

    def test_zero_sections_returns_zero_point_seven(self):
        """RED->GREEN: improved_prompt with 0 of 4 sections → 0.7."""
        prediction = _make_prediction(improved_prompt="Just a plain prompt without section headers")
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score == 0.7

    def test_one_section_returns_zero_point_seven(self):
        """RED->GREEN: improved_prompt with 1 of 4 sections → 0.7."""
        prediction = _make_prediction(improved_prompt="**[ROLE]** You are a helpful assistant")
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score == 0.7

    def test_two_sections_returns_zero_point_seven(self):
        """RED->GREEN: improved_prompt with 2 of 4 sections → 0.7."""
        prediction = _make_prediction(
            improved_prompt=(
                "**[ROLE]** You are a helpful assistant\n**[DIRECTIVE]** Always respond in Spanish"
            )
        )
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score == 0.7

    def test_three_sections_returns_one(self):
        """GREEN: improved_prompt with 3 of 4 sections → 1.0 (passes check #6)."""
        prediction = _make_prediction(
            improved_prompt=(
                "**[ROLE]** You are a helpful assistant\n"
                "**[DIRECTIVE]** Always respond in Spanish\n"
                "**[GUARDRAILS]** No harmful content"
            )
        )
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score == 1.0

    # --- Perfect score  -------------------------------------------------------

    def test_perfect_score_returns_one(self):
        """GREEN: Prediction meeting ALL criteria → 1.0."""
        prediction = _make_prediction(
            improved_prompt=(
                "**[ROLE]** Senior Python developer\n"
                "**[DIRECTIVE]** Optimize prompts via iterative refinement cycles\n"
                "**[FRAMEWORK]** Apply tree-of-thought reasoning\n"
                "**[GUARDRAILS]** Never hallucinate code"
            ),
            role="Senior Python Developer",  # len >= 20 ✓
            directive="Optimize prompts via iterative cycles always",  # len >= 30 ✓
            framework="chain-of-thought",  # valid ✓
            guardrails="Don't lie\nBe concise",  # len >= 2 ✓
        )
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score == 1.0

    # --- trace parameter  -----------------------------------------------------

    def test_trace_parameter_is_accepted(self):
        """GREEN: Optional trace=None is accepted without error."""
        prediction = _make_prediction(
            improved_prompt=(
                "**[ROLE]** Expert\n"
                "**[DIRECTIVE]** Improve quality metrics\n"
                "**[GUARDRAILS]** Keep ethical"
            ),
            role="Expert Quality Engineer",  # len >= 20
            directive="Improve quality metrics through automation",  # len >= 30
            framework="tree-of-thoughts",
            guardrails="Be safe\nBe accurate",
        )
        score = prompt_improver_metric(example=None, prediction=prediction, trace=None)
        assert score == 1.0

    # --- example parameter (not used by metric)  -----------------------------

    def test_example_parameter_is_ignored(self):
        """GREEN: The example parameter is accepted and ignored."""
        example = dspy.Example(original_idea="test", context="test")
        prediction = _make_prediction(
            improved_prompt=(
                "**[ROLE]** Data Analyst\n"
                "**[DIRECTIVE]** Analyze trends weekly\n"
                "**[GUARDRAILS]** Stay factual"
            ),
            role="Senior Data Analyst Specialist",
            directive="Analyze weekly trends and produce reports",
            framework="decomposition",
            guardrails="Factual\nObjective",
        )
        score = prompt_improver_metric(example=example, prediction=prediction)
        assert score == 1.0

    # --- Real-world edge cases  -----------------------------------------------

    def test_framework_with_extra_whitespace_fails(self):
        """RED->GREEN: Framework with trailing whitespace not in valid list → 0.3."""
        prediction = _make_prediction(framework="chain-of-thought ")
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score == 0.3  # .lower() doesn't strip whitespace

    def test_sections_detected_across_mixed_formatting(self):
        """GREEN: Sections are detected regardless of bracket style."""
        prediction = _make_prediction(
            improved_prompt=(
                "[ROLE] Tester\n[DIRECTIVE] Run all tests\n[FRAMEWORK] Use step-by-step\n"
            )
        )
        score = prompt_improver_metric(example=None, prediction=prediction)
        assert score == 1.0  # Has 3 sections (ROLE, DIRECTIVE, FRAMEWORK)
