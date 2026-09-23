"""Provider contracts."""
from __future__ import annotations

from abc import ABC, abstractmethod

from .errors import ProviderNotConfiguredError, ProviderQueryError
from .types import (
    CandidateBatch,
    ProviderCapabilities,
    ProviderDescriptor,
    ProviderReadiness,
    RateLimit,
)


class SearchProvider(ABC):
    """Contract implemented by every first-class scholarly search source."""

    provider_id: str
    display_name: str
    api_version: str
    capabilities: ProviderCapabilities

    @abstractmethod
    def readiness(self) -> ProviderReadiness:
        raise NotImplementedError

    def descriptor(self) -> ProviderDescriptor:
        return ProviderDescriptor(
            provider_id=self.provider_id,
            display_name=self.display_name,
            api_version=self.api_version,
            capabilities=self.capabilities,
            readiness=self.readiness(),
        )

    def probe(self) -> RateLimit | None:
        """Perform a lightweight connection check.

        Concrete network providers override this method. The readiness-only
        fallback keeps third-party/test adapters source-compatible.
        """
        readiness = self.readiness()
        if not readiness.ready:
            raise ProviderNotConfiguredError(
                self.provider_id,
                readiness.detail or "Provider is not configured.",
            )
        return None

    def validate_query(self, query: str) -> str:
        normalized = (query or "").strip()
        if not normalized:
            raise ProviderQueryError(self.provider_id, "Search query must not be blank.")
        return normalized

    def validate_limit(self, limit: int) -> int:
        try:
            normalized = int(limit)
        except (TypeError, ValueError) as exc:
            raise ProviderQueryError(self.provider_id, "Search limit must be an integer.") from exc
        if normalized < 1:
            raise ProviderQueryError(self.provider_id, "Search limit must be at least 1.")
        return normalized

    @abstractmethod
    def search(self, query: str, *, limit: int = 100) -> CandidateBatch:
        """Run a native provider query, paging until ``limit`` or exhaustion."""
        raise NotImplementedError
