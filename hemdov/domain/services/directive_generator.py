"""
Directive Generator - Deterministic directive generation from intent + idea + domain.

Generates task-specific directives without LLM calls.
"""

from __future__ import annotations


class DirectiveGenerator:
    """Generates deterministic directives from intent, idea, and domain.

    The directive describes what the AI should do, not what the user asked.
    It is task-specific, non-empty, and deterministic.
    """

    # Intent-based directive templates
    _TEMPLATES: dict[str, list[str]] = {
        "generate": [
            "Generate a structured response addressing the request.",
            "Create a well-organized output based on the provided requirements.",
            "Produce a clear and actionable response for the stated task.",
        ],
        "debug": [
            "Diagnose the reported issue and propose corrective steps.",
            "Analyze the error and provide a verifiable fix.",
            "Identify the root cause and suggest corrective actions.",
        ],
        "refactor": [
            "Improve the provided content while preserving its core behavior.",
            "Optimize the structure for clarity and maintainability.",
            "Restructure the material to meet the stated objectives.",
        ],
        "explain": [
            "Explain the subject using the supplied context and constraints.",
            "Provide a clear explanation tailored to the stated audience.",
            "Describe the concept with appropriate detail for the context.",
        ],
    }

    # Domain-specific refinements
    _DOMAIN_REFINEMENTS: dict[str, str] = {
        "healthcare": " Ensure clinical accuracy and appropriate terminology.",
        "software": " Include concrete examples and implementation details.",
        "writing": " Focus on clarity, tone, and audience appropriateness.",
        "business": " Emphasize actionable insights and strategic relevance.",
        "education": " Structure for learning comprehension and retention.",
    }

    def generate(self, intent: str, idea: str, domain: str) -> str:
        """Generate directive from intent, idea, and domain.

        Args:
            intent: Intent string (generate, debug, refactor, explain)
            idea: User's original idea (used for length/complexity signal)
            domain: Classified domain

        Returns:
            Non-empty directive string
        """
        # Select template based on intent
        templates = self._TEMPLATES.get(intent, self._TEMPLATES["generate"])
        base_directive = templates[0]

        # Add domain refinement if available
        domain_refinement = self._DOMAIN_REFINEMENTS.get(domain, "")
        return base_directive + domain_refinement
