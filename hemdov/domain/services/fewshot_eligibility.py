"""
FewShotEligibilityGate — filters few-shot examples by domain compatibility BEFORE ranking.

Correct ordering:
  112 examples
  → quality eligibility
  → domain compatibility (this module)
  → lexical/vector ranking
  → similarity threshold
  → length budget
  → injection

This prevents ranking irrelevant domains first when the pool is small.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Sequence

from hemdov.domain.services.catalog_domain_normalizer import (
    get_compatible_domains,
    normalize_catalog_domain,
)

if TYPE_CHECKING:
    from hemdov.domain.services.knn_provider import FewShotExample

logger = logging.getLogger(__name__)

# Thresholds per domain category
DOMAIN_MATCH_THRESHOLD = 0.25
UNKNOWN_DOMAIN_THRESHOLD = 0.45
GENERAL_DOMAIN_THRESHOLD = 0.35


@dataclass(frozen=True)
class EligibilityDecision:
    """Result of evaluating a single example for domain eligibility."""

    accepted: bool
    reason: str | None
    normalized_domain: str
    threshold: float


@dataclass(frozen=True)
class EligibilityResult:
    """Result of evaluating a batch of examples."""

    accepted: list[FewShotExample]
    rejected_count: int
    rejected_by_domain: int
    rejected_general: int
    compatible_domains: frozenset[str]


class FewShotEligibilityGate:
    """
    Filters catalog examples by domain compatibility with the query.

    Rules:
    1. Example normalized_domain in compatible_domains → DOMAIN_MATCH_THRESHOLD
    2. Example normalized_domain == "general" → GENERAL_DOMAIN_THRESHOLD (stricter)
    3. Example normalized_domain == "unknown" → UNKNOWN_DOMAIN_THRESHOLD (strictest)
    4. Otherwise → rejected
    """

    def __init__(
        self,
        query_domain: str,
        domain_threshold: float = DOMAIN_MATCH_THRESHOLD,
        unknown_threshold: float = UNKNOWN_DOMAIN_THRESHOLD,
        general_threshold: float = GENERAL_DOMAIN_THRESHOLD,
    ):
        self.query_domain = query_domain
        self.compatible_domains = get_compatible_domains(query_domain)
        self.domain_threshold = domain_threshold
        self.unknown_threshold = unknown_threshold
        self.general_threshold = general_threshold

    def evaluate_example(self, example: FewShotExample) -> EligibilityDecision:
        """
        Evaluate a single example for domain eligibility.

        Args:
            example: A FewShotExample with metadata attribute

        Returns:
            EligibilityDecision with accepted flag, reason, and threshold
        """
        metadata = getattr(example, "metadata", None) or {}
        raw_domain = metadata.get("domain", "")
        normalized = normalize_catalog_domain(metadata)

        # Case 1: Domain explicitly compatible
        if normalized in self.compatible_domains and normalized != "general":
            return EligibilityDecision(
                accepted=True,
                reason=None,
                normalized_domain=normalized,
                threshold=self.domain_threshold,
            )

        # Case 2: "general" domain — stricter threshold
        if normalized == "general":
            return EligibilityDecision(
                accepted=True,
                reason=None,
                normalized_domain=normalized,
                threshold=self.general_threshold,
            )

        # Case 3: Domain mismatch
        return EligibilityDecision(
            accepted=False,
            reason="domain_mismatch",
            normalized_domain=normalized,
            threshold=0.0,
        )

    def filter(self, examples: Sequence[FewShotExample]) -> EligibilityResult:
        """
        Filter a batch of examples by domain compatibility.

        Args:
            examples: List of FewShotExample objects

        Returns:
            EligibilityResult with accepted examples and stats
        """
        accepted: list[FewShotExample] = []
        rejected_by_domain = 0
        rejected_general = 0

        for example in examples:
            decision = self.evaluate_example(example)
            if decision.accepted:
                accepted.append(example)
            else:
                rejected_by_domain += 1
                if decision.normalized_domain == "general":
                    rejected_general += 1

        return EligibilityResult(
            accepted=accepted,
            rejected_count=rejected_by_domain,
            rejected_by_domain=rejected_by_domain,
            rejected_general=rejected_general,
            compatible_domains=self.compatible_domains,
        )
