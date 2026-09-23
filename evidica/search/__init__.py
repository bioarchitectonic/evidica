"""Federated scholarly search provider layer."""

from .base import SearchProvider
from .crossref import CrossrefEnricher
from .errors import (
    ProviderError,
    ProviderHTTPError,
    ProviderNotConfiguredError,
    ProviderQueryError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTransportError,
    UnknownProviderError,
)
from .europepmc import EuropePMCProvider
from .http import ProviderHttpClient, RequestPolicy, rate_limit_from_headers
from .openalex import OpenAlexProvider
from .pubmed import PubMedProvider
from .registry import ProviderRegistry, build_default_registry
from .types import (
    CandidateBatch,
    CrossrefLicense,
    CrossrefRelation,
    EnrichmentResult,
    NormalizedCandidate,
    ProviderCapabilities,
    ProviderDescriptor,
    ProviderReadiness,
    RateLimit,
    normalize_identifier,
    normalize_identifiers,
)

__all__ = [
    "CandidateBatch",
    "CrossrefEnricher",
    "CrossrefLicense",
    "CrossrefRelation",
    "EnrichmentResult",
    "EuropePMCProvider",
    "NormalizedCandidate",
    "OpenAlexProvider",
    "ProviderCapabilities",
    "ProviderDescriptor",
    "ProviderError",
    "ProviderHTTPError",
    "ProviderHttpClient",
    "ProviderNotConfiguredError",
    "ProviderQueryError",
    "ProviderRateLimitError",
    "ProviderReadiness",
    "ProviderRegistry",
    "ProviderResponseError",
    "ProviderTransportError",
    "PubMedProvider",
    "RateLimit",
    "RequestPolicy",
    "SearchProvider",
    "UnknownProviderError",
    "build_default_registry",
    "normalize_identifier",
    "normalize_identifiers",
    "rate_limit_from_headers",
]
