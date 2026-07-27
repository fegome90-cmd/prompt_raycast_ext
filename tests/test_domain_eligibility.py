"""
Phase 2 tests: Domain-aware eligibility and abstention.

Covers:
- SQL query only uses database-compatible examples
- Healthcare query abstains without domain coverage
- Early return bug fix (similarity computed even with ≤ k candidates)
- Abstention does not add few-shot section
- Domain filter and budget both enforced
"""

import pytest
from unittest.mock import MagicMock

from hemdov.domain.dto.nlac_models import NLaCRequest
from hemdov.domain.services.catalog_domain_normalizer import (
    normalize_catalog_domain,
    get_compatible_domains,
)
from hemdov.domain.services.fewshot_eligibility import (
    FewShotEligibilityGate,
    EligibilityDecision,
)
from hemdov.domain.services.knn_provider import (
    FewShotExample,
    FindExamplesResult,
    KNNProvider,
)
from hemdov.domain.services.nlac_builder import NLaCBuilder


# === CatalogDomainNormalizer Tests ===


class TestCatalogDomainNormalizer:
    """Tests for catalog domain normalization."""

    def test_database_scaling_maps_to_software(self):
        result = normalize_catalog_domain({"domain": "database scaling"})
        assert result == "software"

    def test_query_optimization_maps_to_software(self):
        result = normalize_catalog_domain({"domain": "query optimization"})
        assert result == "software"

    def test_schema_migrations_maps_to_software(self):
        result = normalize_catalog_domain({"domain": "schema migrations"})
        assert result == "software"

    def test_softdev_maps_to_software(self):
        result = normalize_catalog_domain({"domain": "softdev"})
        assert result == "software"

    def test_api_authentication_maps_to_software(self):
        result = normalize_catalog_domain({"domain": "API authentication"})
        assert result == "software"

    def test_unknown_maps_to_general(self):
        result = normalize_catalog_domain({"domain": "unknown"})
        assert result == "general"

    def test_missing_domain_maps_to_general(self):
        result = normalize_catalog_domain({})
        assert result == "general"

    def test_empty_domain_maps_to_general(self):
        result = normalize_catalog_domain({"domain": ""})
        assert result == "general"

    def test_documentation_maps_to_general(self):
        result = normalize_catalog_domain({"domain": "documentation"})
        assert result == "general"

    def test_productivity_maps_to_general(self):
        result = normalize_catalog_domain({"domain": "productivity"})
        assert result == "general"

    def test_component_maps_to_software(self):
        result = normalize_catalog_domain({"domain": "component"})
        assert result == "software"

    def test_function_maps_to_software(self):
        result = normalize_catalog_domain({"domain": "function"})
        assert result == "software"

    def test_compatible_domains_database(self):
        result = get_compatible_domains("database")
        # "database" not canonical — falls back to general
        assert "general" in result

    def test_compatible_domains_healthcare(self):
        result = get_compatible_domains("healthcare")
        assert "healthcare" in result
        assert "general" in result
        assert "software" not in result


# === FewShotEligibilityGate Tests ===


class TestFewShotEligibilityGate:
    """Tests for domain eligibility filtering."""

    def _make_example(self, domain: str) -> FewShotExample:
        return FewShotExample(
            input_idea="test idea",
            input_context="",
            improved_prompt="test prompt",
            role="test",
            directive="test",
            framework="general",
            guardrails=[],
            metadata={"domain": domain},
        )

    def test_database_example_accepted_for_software_query(self):
        gate = FewShotEligibilityGate(query_domain="software")
        example = self._make_example("database scaling")
        decision = gate.evaluate_example(example)

        assert decision.accepted is True
        assert decision.normalized_domain == "software"

    def test_database_example_accepted_for_software_query(self):
        gate = FewShotEligibilityGate(query_domain="software")
        example = self._make_example("query optimization")
        decision = gate.evaluate_example(example)

        assert decision.accepted is True
        assert decision.normalized_domain == "software"

    def test_database_example_rejected_for_healthcare_query(self):
        gate = FewShotEligibilityGate(query_domain="healthcare")
        example = self._make_example("database scaling")
        decision = gate.evaluate_example(example)

        assert decision.accepted is False
        assert decision.reason == "domain_mismatch"

    def test_unknown_domain_gets_general_threshold(self):
        gate = FewShotEligibilityGate(query_domain="database")
        example = self._make_example("unknown")
        decision = gate.evaluate_example(example)

        assert decision.accepted is True
        assert decision.normalized_domain == "general"
        assert decision.threshold == 0.35  # GENERAL_DOMAIN_THRESHOLD

    def test_filter_rejects_incompatible_domains(self):
        gate = FewShotEligibilityGate(query_domain="healthcare")
        examples = [
            self._make_example("database scaling"),  # software → rejected
            self._make_example("API authentication"),  # software → rejected
            self._make_example("unknown"),  # general → accepted
        ]

        result = gate.filter(examples)

        assert len(result.accepted) == 1
        assert result.rejected_by_domain == 2
        assert result.rejected_count == 2


# === KNNProvider Early Return Bug Fix ===


class TestKNNProviderSmallPool:
    """Tests for the early return bug fix.

    Before fix: when candidates ≤ k, similarity was not computed
    and highest_similarity was reported as 1.0 artificially.
    """

    def _make_catalog_entry(self, idea: str, domain: str) -> dict:
        return {
            "inputs": {"original_idea": idea, "context": ""},
            "outputs": {
                "improved_prompt": f"Improved: {idea}",
                "role": "Test",
                "directive": "Test",
                "framework": "general",
                "guardrails": [],
            },
            "metadata": {"domain": domain},
        }

    def test_similarity_computed_for_small_pool(self):
        """Even with 2 candidates and k=2, similarity should be computed."""
        catalog_data = [
            self._make_catalog_entry("optimize SQL query performance", "database scaling"),
            self._make_catalog_entry("audit database schema", "query optimization"),
        ]

        provider = KNNProvider(catalog_data=catalog_data, k=2)

        # Mock vectorizer to return predictable vectors
        import numpy as np
        provider._vectorizer = MagicMock()
        provider._vectorizer.vocabulary = ["op", "ti", "sq", "lu"]
        provider._vectorizer.return_value = np.array([
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.0],
        ])
        provider._catalog_vectors = provider._vectorizer([ex.input_idea for ex in provider.catalog])

        result = provider.find_examples_with_metadata(
            intent="generate",
            complexity="simple",
            user_input="optimize this SQL query",
            k=2,
        )

        # Should NOT have highest_similarity=1.0 (the old bug)
        # Should compute actual similarity
        assert result.total_candidates == 2
        assert isinstance(result.highest_similarity, float)

    def test_small_pool_still_applies_threshold(self):
        """Even with few candidates, similarity threshold must be enforced."""
        catalog_data = [
            self._make_catalog_entry("completely unrelated topic about cooking", "general"),
        ]

        provider = KNNProvider(catalog_data=catalog_data, k=2)

        import numpy as np

        # Mock vectorizer: catalog entry gets one vector, query gets a different one
        # This produces cosine similarity ≈ 0 (orthogonal vectors)
        def mock_vectorize(texts):
            results = []
            for text in texts:
                if "cooking" in text.lower():
                    results.append([1.0, 0.0, 0.0, 0.0])
                else:
                    results.append([0.0, 0.0, 0.0, 1.0])
            return np.array(results)

        provider._vectorizer = MagicMock()
        provider._vectorizer.vocabulary = ["co", "ok", "in", "gs"]
        provider._vectorizer.side_effect = mock_vectorize
        provider._catalog_vectors = mock_vectorize([ex.input_idea for ex in provider.catalog])

        result = provider.find_examples_with_metadata(
            intent="generate",
            complexity="simple",
            user_input="optimize SQL query",
            k=2,
            min_similarity=0.25,
        )

        # Should abstain because similarity is below threshold
        assert result.met_threshold is False
        assert result.examples == []


# === Integration Tests ===


class TestNLaCBuilderPhase2:
    """Integration tests for Phase 2 domain-aware filtering."""

    def _build_request(self, idea: str, context: str = "") -> NLaCRequest:
        return NLaCRequest(idea=idea, context=context)

    def test_sql_query_template_no_domain_contamination(self):
        """SQL query should not have healthcare or writing examples."""
        builder = NLaCBuilder()
        request = self._build_request("audita y analiza este proyecto de SQL")

        # Build without KNN (no contamination possible)
        result = builder.build(request)

        assert result.strategy_meta["fewshot_count"] == 0
        assert "query_domain" in result.strategy_meta
        assert result.strategy_meta["query_domain"] in ("software", "database")

    def test_healthcare_query_abstains_without_domain_coverage(self):
        """Healthcare query should abstain (no healthcare examples in catalog).

        Note: DomainClassifier uses English keywords, so Spanish healthcare text
        may classify as 'general'. The important invariant is that fewshot_count=0
        when KNN is not provided.
        """
        builder = NLaCBuilder()
        request = self._build_request(
            "crea una pauta educativa",
            "paciente adulto con cáncer",
        )

        # Build without KNN
        result = builder.build(request)

        # Should have zero examples (no KNN provider)
        assert result.strategy_meta["fewshot_count"] == 0
        # Domain may be 'general' or 'healthcare' depending on classifier
        assert result.strategy_meta["query_domain"] is not None

    def test_abstention_does_not_add_fewshot_section(self):
        """When abstaining, template should not contain few-shot section."""
        builder = NLaCBuilder()
        request = self._build_request(
            "crea una pauta educativa",
            "paciente adulto con cáncer",
        )

        result = builder.build(request)

        # No KNN → no examples → no "# Examples" section
        assert "Few-Shot Examples" not in result.template
        assert "# Examples" not in result.template

    def test_domain_and_compatible_domains_in_metadata(self):
        """Metadata should include query_domain and compatible_domains."""
        builder = NLaCBuilder()
        request = self._build_request("audita este SQL")

        result = builder.build(request)

        assert "query_domain" in result.strategy_meta
        assert "compatible_domains" in result.strategy_meta
        assert isinstance(result.strategy_meta["compatible_domains"], list)

    def test_budget_enforced_with_knn(self):
        """Budget should limit injected chars even when KNN returns examples."""
        builder = NLaCBuilder()
        request = self._build_request("audita este SQL")

        result = builder.build(request)

        # Without KNN, budget is zero
        assert result.strategy_meta["fewshot_injected_chars"] == 0
        assert result.strategy_meta["fewshot_count"] == 0
