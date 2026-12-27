"""Shared, provider-neutral search and enrichment value objects.

The rest of Evidica should consume these types rather than provider response
shapes.  Every candidate retains the original provider payload so provenance
can be stored losslessly in ``search_hits``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional
import re

from ..util import parse_year


_DOI_URL_RE = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.I)
_PMID_RE = re.compile(r"(\d+)$")
_OPENALEX_RE = re.compile(r"([WASIVCFP]\d+)$", re.I)


def normalize_identifier(scheme: str, value: Any) -> Optional[str]:
    """Return Evidica's canonical representation for a known identifier."""
    if value is None:
        return None
    scheme = str(scheme).strip().lower()
    value = str(value).strip()
    if not value:
        return None
    if scheme == "doi":
        normalized = _DOI_URL_RE.sub("", value).strip().lower()
        return normalized or None
    if scheme == "pmid":
        match = _PMID_RE.search(value.rstrip("/"))
        return match.group(1) if match else None
    if scheme == "pmcid":
        value = value.rstrip("/").rsplit("/", 1)[-1].upper()
        if value and not value.startswith("PMC") and value.isdigit():
            value = f"PMC{value}"
        return value or None
    if scheme == "openalex":
        match = _OPENALEX_RE.search(value.rstrip("/"))
        return match.group(1).upper() if match else None
    if scheme in {"europepmc", "crossref"}:
        return value
    return value


def normalize_identifiers(values: Mapping[str, Any]) -> dict[str, str]:
    normalized: dict[str, str] = {}
    for raw_scheme, raw_value in values.items():
        scheme = str(raw_scheme).strip().lower()
        value = normalize_identifier(scheme, raw_value)
        if scheme and value:
            normalized[scheme] = value
    return normalized


@dataclass(frozen=True)
class ProviderCapabilities:
    """Stable feature flags used by the API and Settings UI."""

    cursor_pagination: bool = False
    reports_total: bool = False
    requires_api_key: bool = False
    enrichment_only: bool = False
    max_page_size: int = 100

    def to_dict(self) -> dict[str, Any]:
        return {
            "cursor_pagination": self.cursor_pagination,
            "reports_total": self.reports_total,
            "requires_api_key": self.requires_api_key,
            "enrichment_only": self.enrichment_only,
            "max_page_size": self.max_page_size,
        }


@dataclass(frozen=True)
class ProviderReadiness:
    """Credential/configuration state without returning any secret values."""

    configured: bool
    ready: bool
    detail: str = ""
    missing: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "configured": self.configured,
            "ready": self.ready,
            "detail": self.detail,
            "missing": list(self.missing),
        }


@dataclass(frozen=True)
class ProviderDescriptor:
    provider_id: str
    display_name: str
    api_version: str
    capabilities: ProviderCapabilities
    readiness: ProviderReadiness

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.provider_id,
            "display_name": self.display_name,
            "api_version": self.api_version,
            "configured": self.readiness.configured,
            "ready": self.readiness.ready,
            "detail": self.readiness.detail,
            "missing": list(self.readiness.missing),
            "capabilities": self.capabilities.to_dict(),
        }


@dataclass(frozen=True)
class RateLimit:
    """Normalized rate/budget signals plus the exact relevant headers."""

    limit: Optional[int] = None
    remaining: Optional[int] = None
    reset: Optional[str] = None
    retry_after: Optional[float] = None
    headers: Mapping[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "limit": self.limit,
            "remaining": self.remaining,
            "reset": self.reset,
            "retry_after": self.retry_after,
            "headers": dict(self.headers),
        }


@dataclass
class NormalizedCandidate:
    """One provider hit in Evidica's normalized scholarly-record shape."""

    provider: str
    provider_record_id: str
    rank: int
    identifiers: dict[str, str] = field(default_factory=dict)
    title: str = ""
    authors: tuple[str, ...] = ()
    journal: str = ""
    year: Optional[int] = None
    abstract: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.provider = self.provider.strip().lower()
        self.provider_record_id = str(self.provider_record_id).strip()
        self.rank = int(self.rank)
        self.identifiers = normalize_identifiers(self.identifiers)
        self.title = (self.title or "").strip()
        self.authors = tuple(str(author).strip() for author in self.authors if str(author).strip())
        self.journal = (self.journal or "").strip()
        self.year = parse_year(self.year)
        self.abstract = (self.abstract or "").strip()

    @property
    def pmid(self) -> Optional[str]:
        return self.identifiers.get("pmid")

    @property
    def pmcid(self) -> Optional[str]:
        return self.identifiers.get("pmcid")

    @property
    def doi(self) -> Optional[str]:
        return self.identifiers.get("doi")

    @property
    def openalex_id(self) -> Optional[str]:
        return self.identifiers.get("openalex")

    @property
    def authors_text(self) -> str:
        return ", ".join(self.authors)

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "provider_record_id": self.provider_record_id,
            "rank": self.rank,
            "identifiers": dict(self.identifiers),
            "title": self.title,
            "authors": list(self.authors),
            "journal": self.journal,
            "year": self.year,
            "abstract": self.abstract,
            "raw": dict(self.raw),
        }

    def as_dict(self) -> dict[str, Any]:
        """Compatibility alias for callers that use dataclass-style naming."""
        return self.to_dict()

    def to_paper_mapping(self) -> dict[str, Any]:
        """Mapping accepted by ``Database.create_paper_from_candidate``."""
        value = self.to_dict()
        value["authors"] = self.authors_text
        value["doi"] = self.doi
        value["pmid"] = self.pmid
        value["pmcid"] = self.pmcid
        return value


@dataclass
class CandidateBatch:
    """A limit-aware search result assembled from one or more API pages."""

    provider: str
    query: str
    candidates: list[NormalizedCandidate] = field(default_factory=list)
    total: Optional[int] = None
    next_cursor: Optional[str] = None
    complete: bool = True
    request_count: int = 0
    rate_limit: Optional[RateLimit] = None
    api_version: str = ""

    @property
    def raw_hits(self) -> int:
        return len(self.candidates)

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "query": self.query,
            "candidates": [candidate.to_dict() for candidate in self.candidates],
            "raw_hits": self.raw_hits,
            "total": self.total,
            "next_cursor": self.next_cursor,
            "complete": self.complete,
            "request_count": self.request_count,
            "rate_limit": self.rate_limit.to_dict() if self.rate_limit else None,
            "api_version": self.api_version,
        }


@dataclass(frozen=True)
class CrossrefRelation:
    relation_type: str
    identifier: str
    identifier_type: str = ""
    asserted_by: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "relation_type": self.relation_type,
            "identifier": self.identifier,
            "identifier_type": self.identifier_type,
            "asserted_by": self.asserted_by,
        }


@dataclass(frozen=True)
class CrossrefLicense:
    url: str
    start: Optional[str] = None
    delay_days: Optional[int] = None
    content_version: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "start": self.start,
            "delay_days": self.delay_days,
            "content_version": self.content_version,
        }


@dataclass
class EnrichmentResult:
    """A non-throwing Crossref lookup result for background enrichment."""

    provider: str
    doi: str
    status: str
    fields: dict[str, Any] = field(default_factory=dict)
    relations: tuple[CrossrefRelation, ...] = ()
    licenses: tuple[CrossrefLicense, ...] = ()
    raw: Mapping[str, Any] = field(default_factory=dict)
    error: Optional[str] = None
    retryable: bool = False
    rate_limit: Optional[RateLimit] = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def fill_missing(self, current: Mapping[str, Any]) -> dict[str, Any]:
        """Return only fields that can safely fill blank local metadata."""
        return {
            key: value
            for key, value in self.fields.items()
            if value not in (None, "", [], ())
            and current.get(key) in (None, "", [], ())
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "doi": self.doi,
            "status": self.status,
            "fields": dict(self.fields),
            "relations": [relation.to_dict() for relation in self.relations],
            "licenses": [license_.to_dict() for license_ in self.licenses],
            "raw": dict(self.raw),
            "error": self.error,
            "retryable": self.retryable,
            "rate_limit": self.rate_limit.to_dict() if self.rate_limit else None,
        }
