"""Cache repository port for domain layer - hexagonal architecture.

This port defines the contract for cache persistence used by PromptCache.
The domain service depends on this Protocol, while infrastructure provides
concrete implementations.

Implementations must handle their own infrastructure errors internally
and return None / False / empty defaults on failure rather than raising
infrastructure-specific exceptions into the domain layer.
"""

from typing import Protocol, runtime_checkable


@runtime_checkable
class CacheRepository(Protocol):
    """Repository interface for prompt cache persistence.

    Defines the contract for storing and retrieving cached prompts.
    All methods should handle infrastructure errors internally and
    return safe default values on failure.

    Implementations: SQLitePromptRepository, InMemoryCacheRepository, etc.
    """

    async def get_cached_prompt(self, cache_key: str) -> dict | None:
        """Retrieve cached prompt by cache key.

        Args:
            cache_key: SHA256 hash of (idea + context + mode)

        Returns:
            Dict with cached prompt data or None if not found or on error
        """
        ...

    async def cache_prompt(self, cache_key: str, prompt_id: str, improved_prompt: str) -> bool:
        """Store prompt in cache.

        Args:
            cache_key: SHA256 hash of (idea + context + mode)
            prompt_id: ID of the PromptObject
            improved_prompt: The prompt template to cache

        Returns:
            True if cached successfully, False on error
        """
        ...

    async def update_cache_access(self, cache_key: str) -> bool:
        """Update hit_count and last_accessed for cache entry.

        Args:
            cache_key: SHA256 hash of (idea + context + mode)

        Returns:
            True if updated successfully, False on error
        """
        ...

    async def delete_cached_prompt(self, cache_key: str) -> bool:
        """Delete prompt from cache.

        Args:
            cache_key: SHA256 hash of (idea + context + mode)

        Returns:
            True if deleted, False if not found or on error
        """
        ...

    async def get_cache_stats(self) -> dict:
        """Get cache statistics.

        Returns:
            Dict with cache metrics or empty dict on error
        """
        ...

    async def clear_cache(self) -> int:
        """Clear all cache entries.

        Returns:
            Number of entries cleared, 0 on error
        """
        ...
