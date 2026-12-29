"""
Domain Classifier - Deterministic domain classification from idea + context.

Classifies requests into domains using keyword-based rules.
No LLM calls. Fully deterministic and testable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class DomainClassification:
    """Result of domain classification."""

    domain: str  # "software" | "healthcare" | "writing" | "business" | "education" | "general"
    confidence: float  # 0.0 to 1.0 (deterministic signal, not calibrated probability)
    matched_signals: tuple[str, ...]
    source: str  # "keyword-match" | "fallback"


class DomainClassifier:
    """Deterministic domain classifier using keyword signals.

    Classification is based on weighted keyword groups.
    Both idea and context are inspected.
    No external service calls.
    """

    # Domain keyword groups (case-insensitive matching)
    _DOMAIN_KEYWORDS: dict[str, list[str]] = {
        "healthcare": [
            "patient", "clinical", "oncology", "nursing", "diagnosis", "treatment",
            "hospital", "caregiver", "intensive care", "medical", "health",
            "deterioration", "symptom", "medication", "therapy", "surgical",
        ],
        "software": [
            "code", "python", "typescript", "javascript", "api", "refactor",
            "bug", "stack trace", "dependency", "function", "class", "module",
            "backend", "frontend", "database", "sql", "test", "debug",
            "error", "exception", "deploy", "docker", "kubernetes",
        ],
        "writing": [
            "rewrite", "document", "audience", "tone", "paragraph", "article",
            "communication", "editorial", "proofread", "summarize", "summary",
            "newsletter", "blog", "content", "copywriting", "style",
        ],
        "business": [
            "strategy", "market", "customer", "revenue", "growth", "pitch",
            "investor", "fundraising", "financial", "budget", "roi",
            "stakeholder", "quarterly", "forecast", "pipeline",
        ],
        "education": [
            "curriculum", "lesson", "student", "teaching", "learning",
            "course", "syllabus", "assessment", "pedagogy", "tutorial",
            "workshop", "training", "mentor", "tutor",
        ],
    }

    # Minimum signals for confidence levels
    _CONFIDENCE_MULTIPLE = 1.0  # 2+ unambiguous signals
    _CONFIDENCE_STRONG = 0.7  # 1 strong or several moderate
    _CONFIDENCE_WEAK = 0.4  # weak or conflicting
    _CONFIDENCE_NONE = 0.0  # no useful evidence

    def classify(self, idea: str, context: str) -> DomainClassification:
        """Classify domain from idea and context.

        Args:
            idea: User's raw idea or prompt text
            context: Additional context

        Returns:
            DomainClassification with domain, confidence, signals, source
        """
        combined = f"{idea} {context}".lower()

        # Count matches per domain
        domain_scores: dict[str, list[str]] = {}
        for domain, keywords in self._DOMAIN_KEYWORDS.items():
            matches = []
            for keyword in keywords:
                if re.search(r"\b" + re.escape(keyword) + r"\b", combined):
                    matches.append(keyword)
            if matches:
                domain_scores[domain] = matches

        # No matches → general
        if not domain_scores:
            return DomainClassification(
                domain="general",
                confidence=self._CONFIDENCE_NONE,
                matched_signals=(),
                source="fallback",
            )

        # Find domain with most matches
        best_domain = max(domain_scores, key=lambda d: len(domain_scores[d]))
        best_matches = domain_scores[best_domain]
        match_count = len(best_matches)

        # Calculate confidence based on match count
        if match_count >= 2:
            confidence = self._CONFIDENCE_MULTIPLE
        elif match_count == 1:
            confidence = self._CONFIDENCE_STRONG
        else:
            confidence = self._CONFIDENCE_WEAK

        # Check for conflicting signals (multiple domains with matches)
        if len(domain_scores) > 1:
            # Any domain with 2+ matches is a strong competitor
            strong_competitors = sum(
                1 for matches in domain_scores.values() if len(matches) >= 2
            )
            if strong_competitors > 1:
                confidence = min(confidence, self._CONFIDENCE_WEAK)

        return DomainClassification(
            domain=best_domain,
            confidence=confidence,
            matched_signals=tuple(best_matches),
            source="keyword-match",
        )
