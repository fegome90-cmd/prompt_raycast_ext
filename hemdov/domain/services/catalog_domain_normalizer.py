"""
CatalogDomainNormalizer — maps heterogeneous catalog domains to a canonical taxonomy.

The catalog contains 54 unique domain values across 112 examples:
"database scaling", "query optimization", "softdev", "API authentication", etc.

This module normalizes them to the6 canonical domains used by DomainClassifier:
  software, healthcare, writing, business, education, general

The original domain is preserved as `source_domain` in metadata.
"""

import logging
from typing import Mapping

logger = logging.getLogger(__name__)

# Canonical domains matching DomainClassifier output
CANONICAL_DOMAINS = frozenset({
    "software",
    "healthcare",
    "writing",
    "business",
    "education",
    "general",
})

# Mapping: catalog domain string → canonical domain
_DOMAIN_MAP: dict[str, str] = {
    # Database
    "database scaling": "software",
    "query optimization": "software",
    "schema migrations": "software",
    "data": "software",
    "data management patterns": "software",
    "connection management": "software",
    "index optimization": "software",
    "indexing strategy": "software",

    # Software
    "softdev": "software",
    "component": "software",
    "function": "software",
    "hook": "software",
    "api": "software",
    "REST API design": "software",
    "GraphQL schema design": "software",
    "GraphQL optimization": "software",
    "gRPC service design": "software",
    "gRPC error handling": "software",
    "API management": "software",
    "API pagination": "software",
    "webhook implementation": "software",
    "batch processing": "software",
    "code splitting": "software",
    "lazy loading": "software",
    "event-driven architecture": "software",
    "architectural decisions": "software",
    "distributed transactions": "software",
    "caching strategy": "software",
    "caching strategies": "software",
    "serverless computing": "software",

    # Security (→ software)
    "authentication systems": "software",
    "API authentication": "software",
    "access control": "software",
    "input sanitization": "software",
    "API protection": "software",
    "API key management": "software",
    "web security": "software",
    "HTTP security": "software",
    "CSRF protection": "software",

    # Infrastructure (→ software)
    "container orchestration": "software",
    "containerization": "software",
    "CI/CD pipelines": "software",
    "Infrastructure as Code": "software",
    "monitoring and alerting": "software",
    "deployment strategies": "software",
    "Kubernetes packaging": "software",

    # AI/ML (→ software)
    "aiml": "software",
    "machine-learning": "software",
    "nlp": "software",

    # Prompt engineering (→ software, niche)
    "prompt-engineering": "software",

    # Documentation (→ general)
    "documentation": "general",

    # Productivity (→ general)
    "productivity": "general",

    # Other (→ general)
    "other": "general",
}

# Domains that are recognized but have no good canonical match
# These should be normalized to "general" with a warning
_UNMAPPABLE_DOMAINS = frozenset({"unknown", "NO_DOMAIN"})


def normalize_catalog_domain(metadata: Mapping[str, object]) -> str:
    """
    Normalize a catalog example's domain to canonical taxonomy.

    Args:
        metadata: Example metadata dict (must contain 'domain' key)

    Returns:
        Canonical domain string (one of CANONICAL_DOMAINS)
    """
    raw_domain = str(metadata.get("domain", "")).strip()

    if not raw_domain or raw_domain in _UNMAPPABLE_DOMAINS:
        return "general"

    # Direct lookup
    normalized = _DOMAIN_MAP.get(raw_domain)
    if normalized:
        return normalized

    # Case-insensitive lookup
    lower_domain = raw_domain.lower()
    for key, value in _DOMAIN_MAP.items():
        if key.lower() == lower_domain:
            return value

    # Fuzzy match: check if any canonical domain appears as substring
    for canonical in CANONICAL_DOMAINS:
        if canonical in lower_domain:
            return canonical

    # Default: treat unknown as general
    logger.debug(
        f"Unmapped catalog domain '{raw_domain}' → normalized to 'general'"
    )
    return "general"


def get_compatible_domains(query_domain: str) -> frozenset[str]:
    """
    Get domains compatible with the query domain for KNN filtering.

    Args:
        query_domain: Canonical domain from DomainClassifier

    Returns:
        Set of compatible canonical domains
    """
    compatibility: dict[str, frozenset[str]] = {
        "software": frozenset({"software", "general"}),
        "database": frozenset({"software", "general"}),
        "healthcare": frozenset({"healthcare", "general"}),
        "writing": frozenset({"writing", "general"}),
        "business": frozenset({"business", "general"}),
        "education": frozenset({"education", "general"}),
        "general": frozenset({"general"}),
    }
    return compatibility.get(query_domain, frozenset({"general"}))
