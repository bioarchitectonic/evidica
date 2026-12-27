"""Runtime registry for first-class search providers."""
from __future__ import annotations

from typing import Iterable, Optional

from .base import SearchProvider
from .errors import UnknownProviderError
from .http import RequestPolicy


class ProviderRegistry:
    def __init__(self, providers: Iterable[SearchProvider] = ()) -> None:
        self._providers: dict[str, SearchProvider] = {}
        for provider in providers:
            self.register(provider)

    def register(self, provider: SearchProvider, *, replace: bool = False) -> None:
        provider_id = provider.provider_id.strip().lower()
        if provider_id in self._providers and not replace:
            raise ValueError(f"Provider already registered: {provider_id}")
        self._providers[provider_id] = provider

    def get(self, provider_id: str) -> SearchProvider:
        normalized = (provider_id or "").strip().lower()
        try:
            return self._providers[normalized]
        except KeyError as exc:
            raise UnknownProviderError(
                normalized or "unknown",
                f"Unknown search provider: {provider_id!r}",
            ) from exc

    def all(self) -> tuple[SearchProvider, ...]:
        return tuple(self._providers.values())

    def descriptors(self) -> list[dict]:
        return [provider.descriptor().to_dict() for provider in self.all()]

    def search(self, provider_id: str, query: str, *, limit: int = 100):
        return self.get(provider_id).search(query, limit=limit)


def build_default_registry(
    *,
    email: str = "",
    ncbi_api_key: Optional[str] = None,
    openalex_api_key: Optional[str] = None,
    session=None,
    request_policy: Optional[RequestPolicy] = None,
    sleeper=None,
) -> ProviderRegistry:
    """Build the beta registry without reading global settings or secrets."""
    from .europepmc import EuropePMCProvider
    from .openalex import OpenAlexProvider
    from .pubmed import PubMedProvider

    common = {"session": session, "request_policy": request_policy}
    if sleeper is not None:
        common["sleeper"] = sleeper
    return ProviderRegistry(
        (
            PubMedProvider(
                email=email,
                api_key=ncbi_api_key,
                **common,
            ),
            OpenAlexProvider(
                api_key=openalex_api_key,
                email=email,
                **common,
            ),
            EuropePMCProvider(**common),
        )
    )
