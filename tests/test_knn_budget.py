"""Tests for KNN few-shot injection budget and abstention.

Phase 0+1: Budget limits and fail-closed behavior.
"""

import pytest

from hemdov.domain.services.knn_provider import FewShotExample, KNNProvider
from hemdov.domain.services.nlac_builder import (
    MAX_EXAMPLE_OUTPUT_CHARS,
    MAX_FEWSHOT_EXAMPLES,
    MAX_TOTAL_FEWSHOT_CHARS,
    FewShotBudget,
    NLaCBuilder,
    render_fewshot_example,
)
from hemdov.domain.dto.nlac_models import NLaCRequest


def _make_example(
    input_idea: str = "test idea",
    output: str = "test output",
    context: str = "",
) -> FewShotExample:
    """Create a minimal FewShotExample for testing."""
    return FewShotExample(
        input_idea=input_idea,
        input_context=context,
        improved_prompt=output,
        role="TestRole",
        directive="Test directive",
        framework="general",
        guardrails=[],
    )


class TestRenderFewShotExample:
    """Test the render_fewshot_example function."""

    def test_short_example_rendered_completely(self):
        """Short examples are rendered without truncation."""
        ex = _make_example(output="Short output")
        rendered = render_fewshot_example(ex)
        assert rendered is not None
        assert "Short output" in rendered

    def test_long_output_truncated(self):
        """Long outputs are truncated at max_output_chars."""
        long_output = "word " * 200  # ~1000 chars
        ex = _make_example(output=long_output)
        rendered = render_fewshot_example(ex, max_output_chars=600)
        assert rendered is not None
        assert len(rendered) < len(long_output)

    def test_extremely_large_output_excluded(self):
        """Outputs that can't be summarized are excluded (returns None)."""
        # Output that's 90% of a huge string — truncation would lose >70%
        huge_output = "x" * 5000
        ex = _make_example(output=huge_output)
        rendered = render_fewshot_example(ex, max_output_chars=200)
        # Should return None because truncated version < 30% of original
        assert rendered is None

    def test_context_included_when_short(self):
        """Short context is included in rendered output."""
        ex = _make_example(context="Short context")
        rendered = render_fewshot_example(ex)
        assert "Short context" in rendered

    def test_long_context_truncated(self):
        """Long context is truncated."""
        long_ctx = "word " * 100
        ex = _make_example(context=long_ctx)
        rendered = render_fewshot_example(ex, max_input_chars=100)
        assert rendered is not None
        assert "..." in rendered

    def test_no_context_omitted(self):
        """Empty context is not rendered."""
        ex = _make_example(context="")
        rendered = render_fewshot_example(ex)
        assert rendered is not None
        assert "Context" not in rendered


class TestFewShotBudget:
    """Test FewShotBudget dataclass."""

    def test_remaining_decreases_with_injection(self):
        """Remaining budget decreases as examples are injected."""
        budget = FewShotBudget(max_total_chars=1000, injected_chars=300)
        assert budget.remaining() == 700

    def test_remaining_never_negative(self):
        """Remaining budget never goes below zero."""
        budget = FewShotBudget(max_total_chars=100, injected_chars=200)
        assert budget.remaining() == 0

    def test_defaults_match_constants(self):
        """Default values match module constants."""
        budget = FewShotBudget()
        assert budget.max_examples == MAX_FEWSHOT_EXAMPLES
        assert budget.max_output_chars == MAX_EXAMPLE_OUTPUT_CHARS
        assert budget.max_total_chars == MAX_TOTAL_FEWSHOT_CHARS


class TestKNNBudgetEnforcement:
    """Test that NLaCBuilder enforces budget limits."""

    def test_sql_query_template_within_budget(self):
        """SQL audit query produces template within budget limits."""
        builder = NLaCBuilder()
        req = NLaCRequest(idea="audita y analiza este proyecto de SQL", context="")
        obj = builder.build(req)

        # Base template should be small without KNN
        assert len(obj.template) < 500
        assert obj.strategy_meta["fewshot_count"] == 0

    def test_no_knn_provider_clean_template(self):
        """Without KNN provider, template has no examples section."""
        builder = NLaCBuilder(knn_provider=None)
        req = NLaCRequest(idea="Create a function", context="Python")
        obj = builder.build(req)

        assert "# Examples" not in obj.template
        assert obj.strategy_meta["fewshot_count"] == 0
        assert obj.strategy_meta["knn_enabled"] is False

    def test_observability_metadata_present(self):
        """Strategy meta includes KNN observability fields."""
        builder = NLaCBuilder(knn_provider=None)
        req = NLaCRequest(idea="Test", context="")
        obj = builder.build(req)

        meta = obj.strategy_meta
        assert "fewshot_count" in meta
        assert "fewshot_injected_chars" in meta
        assert "fewshot_highest_similarity" in meta
        assert "fewshot_met_threshold" in meta
        assert "fewshot_rejected_reason" in meta

    def test_budget_constants_are_conservative(self):
        """Budget constants are set to conservative values."""
        assert MAX_FEWSHOT_EXAMPLES <= 3
        assert MAX_EXAMPLE_OUTPUT_CHARS <= 1000
        assert MAX_TOTAL_FEWSHOT_CHARS <= 2000
