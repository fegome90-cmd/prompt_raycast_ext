"""
Tests for DirectiveGenerator - deterministic directive generation.
"""

import pytest

from hemdov.domain.services.directive_generator import DirectiveGenerator


class TestDirectiveGenerator:
    """Test DirectiveGenerator deterministic directive generation."""

    @pytest.fixture
    def generator(self):
        return DirectiveGenerator()

    def test_generate_intent(self, generator):
        """Generate intent produces creation-focused directive."""
        directive = generator.generate("generate", "Create a REST API", "software")
        assert directive
        assert len(directive) > 10
        assert "Generate" in directive or "Create" in directive or "Producing" in directive.lower()

    def test_debug_intent(self, generator):
        """Debug intent produces diagnostic directive."""
        directive = generator.generate("debug", "Fix this error", "software")
        assert directive
        assert "Diagnos" in directive or "Analyz" in directive or "Identif" in directive

    def test_refactor_intent(self, generator):
        """Refactor intent produces improvement directive."""
        directive = generator.generate("refactor", "Optimize this code", "software")
        assert directive
        assert "Improv" in directive or "Optimiz" in directive or "Restructur" in directive

    def test_explain_intent(self, generator):
        """Explain intent produces explanation directive."""
        directive = generator.generate("explain", "How does this work", "software")
        assert directive
        assert "Explain" in directive or "Provide" in directive or "Describe" in directive

    def test_deterministic(self, generator):
        """Same input produces identical directive."""
        d1 = generator.generate("generate", "Create a checklist", "healthcare")
        d2 = generator.generate("generate", "Create a checklist", "healthcare")
        assert d1 == d2

    def test_never_equals_fallback(self, generator):
        """Directive never equals the old fictitious fallback."""
        for intent in ["generate", "debug", "refactor", "explain"]:
            for domain in ["software", "healthcare", "writing", "general"]:
                directive = generator.generate(intent, "test idea", domain)
                assert directive != "Help with the request"

    def test_domain_refinement_added(self, generator):
        """Domain-specific refinement is appended."""
        sw_directive = generator.generate("generate", "test", "software")
        hc_directive = generator.generate("generate", "test", "healthcare")
        # They should differ due to domain refinement
        assert sw_directive != hc_directive

    def test_empty_idea_still_produces_directive(self, generator):
        """Even with empty idea, directive is generated."""
        directive = generator.generate("generate", "", "software")
        assert directive
        assert len(directive) > 10

    def test_unknown_domain_no_crash(self, generator):
        """Unknown domain doesn't crash, just omits refinement."""
        directive = generator.generate("generate", "test", "unknown-domain")
        assert directive
        assert len(directive) > 10
