"""
Tests for DomainClassifier - deterministic domain classification.
"""

import pytest

from hemdov.domain.services.domain_classifier import DomainClassifier, DomainClassification


class TestDomainClassifier:
    """Test DomainClassifier keyword-based classification."""

    @pytest.fixture
    def classifier(self):
        return DomainClassifier()

    def test_healthcare_domain(self, classifier):
        """Healthcare keywords detect healthcare domain."""
        result = classifier.classify(
            idea="Create a checklist for detecting clinical deterioration",
            context="Adult oncology intensive care unit",
        )
        assert result.domain == "healthcare"
        assert result.confidence >= 0.7
        assert "clinical" in result.matched_signals

    def test_software_domain(self, classifier):
        """Software keywords detect software domain."""
        result = classifier.classify(
            idea="Refactor this Python service to reduce coupling",
            context="Backend application using dependency injection",
        )
        assert result.domain == "software"
        assert result.confidence >= 0.7
        assert any("python" in s or "refactor" in s or "backend" in s for s in result.matched_signals)

    def test_writing_domain(self, classifier):
        """Writing keywords detect writing domain."""
        result = classifier.classify(
            idea="Rewrite this informational document for family caregivers",
            context="The audience has no clinical training",
        )
        assert result.domain == "writing"
        assert result.confidence >= 0.7
        assert any("rewrite" in s or "document" in s or "audience" in s for s in result.matched_signals)

    def test_business_domain(self, classifier):
        """Business keywords detect business domain."""
        result = classifier.classify(
            idea="Create a pitch deck for investors",
            context="Series A fundraising round",
        )
        assert result.domain == "business"
        assert result.confidence >= 0.7

    def test_education_domain(self, classifier):
        """Education keywords detect education domain."""
        result = classifier.classify(
            idea="Design a curriculum for learning Python",
            context="Beginner students with no programming experience",
        )
        assert result.domain == "education"
        assert result.confidence >= 0.7

    def test_ambiguous_input_uses_fallback(self, classifier):
        """Ambiguous input with no domain signals returns general."""
        result = classifier.classify(idea="Do something", context="")
        assert result.domain == "general"
        assert result.confidence == 0.0
        assert result.source == "fallback"
        assert len(result.matched_signals) == 0

    def test_empty_context(self, classifier):
        """Empty context still classifies from idea."""
        result = classifier.classify(
            idea="Fix this Python bug in the API",
            context="",
        )
        assert result.domain == "software"
        assert result.confidence > 0

    def test_case_insensitive(self, classifier):
        """Classification is case-insensitive."""
        result1 = classifier.classify("Python code", "")
        result2 = classifier.classify("python code", "")
        result3 = classifier.classify("PYTHON CODE", "")
        assert result1.domain == result2.domain == result3.domain

    def test_deterministic(self, classifier):
        """Same input produces identical output."""
        r1 = classifier.classify("Create a clinical checklist", "Hospital setting")
        r2 = classifier.classify("Create a clinical checklist", "Hospital setting")
        assert r1.domain == r2.domain
        assert r1.confidence == r2.confidence
        assert r1.matched_signals == r2.matched_signals

    def test_conflicting_signals_reduce_confidence(self, classifier):
        """Mixed domain signals reduce confidence."""
        result = classifier.classify(
            idea="Refactor this patient data processing code",
            context="Clinical application with Python backend",
        )
        # Both healthcare and software signals present
        assert result.domain in ("healthcare", "software")
        assert result.confidence <= 0.7  # Reduced due to conflict

    def test_multiple_matches_increase_confidence(self, classifier):
        """Multiple keywords in same domain increase confidence."""
        result = classifier.classify(
            idea="Debug this Python code error exception stack trace",
            context="Backend API module function class",
        )
        assert result.domain == "software"
        assert result.confidence == 1.0  # Multiple matches
