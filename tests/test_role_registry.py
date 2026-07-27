"""
Tests for RoleRegistry - domain-aware role selection.
"""

import pytest

from hemdov.domain.services.role_registry import RoleRegistry, RoleSelection


class TestRoleRegistry:
    """Test RoleRegistry domain-aware role selection."""

    @pytest.fixture
    def registry(self):
        return RoleRegistry()

    def test_software_generate_simple(self, registry):
        """Software + generate + simple → Software Developer."""
        result = registry.select("software", "generate", "simple")
        assert result.role == "Software Developer"
        assert result.source == "registry"

    def test_software_debug_complex(self, registry):
        """Software + debug + complex → Expert Systems Diagnostics Engineer."""
        result = registry.select("software", "debug", "complex")
        assert result.role == "Expert Systems Diagnostics Engineer"
        assert result.source == "registry"

    def test_healthcare_generate(self, registry):
        """Healthcare requests get non-software roles."""
        result = registry.select("healthcare", "generate", "simple")
        assert result.role == "Health Communication Specialist"
        assert "Developer" not in result.role
        assert "Software Engineer" not in result.role
        assert result.source == "registry"

    def test_healthcare_debug(self, registry):
        """Healthcare debug gets clinical role."""
        result = registry.select("healthcare", "debug", "moderate")
        assert result.role == "Quality Improvement Specialist"
        assert result.source == "registry"

    def test_writing_refactor(self, registry):
        """Writing + refactor → Editor role."""
        result = registry.select("writing", "refactor", "simple")
        assert result.role == "Editor"
        assert result.source == "registry"

    def test_writing_explain(self, registry):
        """Writing + explain → Communications role."""
        result = registry.select("writing", "explain", "moderate")
        assert result.role == "Technical Writer"
        assert result.source == "registry"

    def test_business_generate(self, registry):
        """Business requests get business roles."""
        result = registry.select("business", "generate", "simple")
        assert result.role == "Business Analyst"
        assert result.source == "registry"

    def test_education_explain(self, registry):
        """Education + explain → Teaching role."""
        result = registry.select("education", "explain", "simple")
        assert result.role == "Teaching Specialist"
        assert result.source == "registry"

    def test_unknown_domain_uses_global_fallback(self, registry):
        """Unknown domain uses global fallback when not in registry."""
        result = registry.select("unknown-domain", "generate", "simple")
        assert result.source == "global-fallback"
        assert result.role == "Generalist Problem-Solving Specialist"

    def test_global_fallback(self, registry):
        """Completely unknown domain uses global fallback."""
        result = registry.select("nonexistent", "nonexistent", "nonexistent")
        assert result.role == "Generalist Problem-Solving Specialist"
        assert result.source == "global-fallback"

    def test_neutral_fallback_role(self, registry):
        """Ambiguous request uses neutral fallback."""
        result = registry.select("general", "generate", "simple")
        # general is not in registry, should fall back
        assert result.source in ("domain-default", "global-fallback")
        assert result.role  # Non-empty

    def test_role_source_is_tracked(self, registry):
        """Role source is always set."""
        for domain in ["software", "healthcare", "writing", "unknown"]:
            result = registry.select(domain, "generate", "simple")
            assert result.source in ("registry", "domain-default", "global-fallback")
