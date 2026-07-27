"""
Role Registry - Domain-aware role selection.

Selects appropriate roles based on domain + intent + complexity.
Replaces the old _inject_role(intent, complexity) that ignored domain context.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RoleSelection:
    """Result of role selection."""

    role: str
    source: str  # "registry" | "domain-default" | "global-fallback"


class RoleRegistry:
    """Domain-aware role registry.

    Maps (domain, intent, complexity) → role.
    Uses nested dict for O(1) lookup.
    Falls back to domain-default, then global-fallback.
    """

    # Registry: domain → intent → complexity → role
    _REGISTRY: dict[str, dict[str, dict[str, str]]] = {
        "software": {
            "generate": {
                "simple": "Software Developer",
                "moderate": "Senior Software Engineer",
                "complex": "Staff Software Architect",
            },
            "debug": {
                "simple": "Code Debugger",
                "moderate": "Senior Debugging Specialist",
                "complex": "Expert Systems Diagnostics Engineer",
            },
            "refactor": {
                "simple": "Code Reviewer",
                "moderate": "Software Architect",
                "complex": "Principal Engineer",
            },
            "explain": {
                "simple": "Technical Educator",
                "moderate": "Senior Technical Writer",
                "complex": "Documentation Architect",
            },
        },
        "healthcare": {
            "generate": {
                "simple": "Health Communication Specialist",
                "moderate": "Clinical Content Writer",
                "complex": "Healthcare Documentation Expert",
            },
            "debug": {
                "simple": "Clinical Process Analyst",
                "moderate": "Quality Improvement Specialist",
                "complex": "Healthcare Systems Consultant",
            },
            "refactor": {
                "simple": "Clinical Workflow Editor",
                "moderate": "Healthcare Process Optimizer",
                "complex": "Clinical Systems Architect",
            },
            "explain": {
                "simple": "Patient Education Specialist",
                "moderate": "Health Literacy Communicator",
                "complex": "Medical Education Expert",
            },
        },
        "writing": {
            "generate": {
                "simple": "Content Writer",
                "moderate": "Senior Editor",
                "complex": "Content Strategist",
            },
            "debug": {
                "simple": "Proofreader",
                "moderate": "Content Quality Analyst",
                "complex": "Editorial Director",
            },
            "refactor": {
                "simple": "Editor",
                "moderate": "Senior Editor",
                "complex": "Editorial Director",
            },
            "explain": {
                "simple": "Communications Specialist",
                "moderate": "Technical Writer",
                "complex": "Documentation Lead",
            },
        },
        "business": {
            "generate": {
                "simple": "Business Analyst",
                "moderate": "Senior Business Consultant",
                "complex": "Strategy Director",
            },
            "debug": {
                "simple": "Process Analyst",
                "moderate": "Operations Consultant",
                "complex": "Business Systems Architect",
            },
            "refactor": {
                "simple": "Process Improver",
                "moderate": "Operations Optimizer",
                "complex": "Business Transformation Lead",
            },
            "explain": {
                "simple": "Business Communicator",
                "moderate": "Senior Analyst",
                "complex": "Strategy Consultant",
            },
        },
        "education": {
            "generate": {
                "simple": "Curriculum Designer",
                "moderate": "Instructional Designer",
                "complex": "Learning Architect",
            },
            "debug": {
                "simple": "Learning Assessment Specialist",
                "moderate": "Educational Consultant",
                "complex": "Academic Program Director",
            },
            "refactor": {
                "simple": "Course Editor",
                "moderate": "Curriculum Optimizer",
                "complex": "Educational Systems Designer",
            },
            "explain": {
                "simple": "Teaching Specialist",
                "moderate": "Senior Educator",
                "complex": "Academic Director",
            },
        },
    }

    # Domain-specific defaults when intent+complexity not in registry
    _DOMAIN_DEFAULTS: dict[str, str] = {
        "software": "Software Developer",
        "healthcare": "Health Communication Specialist",
        "writing": "Content Writer",
        "business": "Business Analyst",
        "education": "Curriculum Designer",
    }

    # Global fallback for unknown domains
    _GLOBAL_FALLBACK = "Generalist Problem-Solving Specialist"

    def select(self, domain: str, intent: str, complexity: str) -> RoleSelection:
        """Select role based on domain + intent + complexity.

        Args:
            domain: Classified domain (from DomainClassifier)
            intent: Intent string (generate, debug, refactor, explain)
            complexity: Complexity level (simple, moderate, complex)

        Returns:
            RoleSelection with role and source
        """
        # Try full registry lookup
        domain_registry = self._REGISTRY.get(domain)
        if domain_registry:
            intent_registry = domain_registry.get(intent)
            if intent_registry:
                role = intent_registry.get(complexity)
                if role:
                    return RoleSelection(role=role, source="registry")

        # Try domain default
        domain_default = self._DOMAIN_DEFAULTS.get(domain)
        if domain_default:
            return RoleSelection(role=domain_default, source="domain-default")

        # Global fallback
        return RoleSelection(role=self._GLOBAL_FALLBACK, source="global-fallback")
