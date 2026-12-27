"""Crossref DOI singleton enrichment.

``enrich`` never raises a provider exception: background enrichment failures
are represented as ``EnrichmentResult`` so they cannot fail a completed search
run or overwrite locally verified metadata.
"""
from __future__ import annotations

from collections.abc import Mapping
from html import unescape
from typing import Callable, Optional
from urllib.parse import quote
import re
import time

import requests

from .. import __version__
from .errors import ProviderError, ProviderHTTPError, ProviderResponseError
from .http import ProviderHttpClient, RequestPolicy
from .types import (
    CrossrefLicense,
    CrossrefRelation,
    EnrichmentResult,
    ProviderCapabilities,
    ProviderDescriptor,
    ProviderReadiness,
    normalize_identifier,
)
from ..util import parse_year


CROSSREF = "https://api.crossref.org"
_TAG_RE = re.compile(r"<[^>]+>")


class CrossrefEnricher:
    provider_id = "crossref"
    display_name = "Crossref"
    api_version = "REST v1"
    capabilities = ProviderCapabilities(
        cursor_pagination=False,
        reports_total=False,
        requires_api_key=False,
        enrichment_only=True,
        max_page_size=1,
    )

    def __init__(
        self,
        *,
        email: str = "",
        session: Optional[requests.Session] = None,
        request_policy: Optional[RequestPolicy] = None,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.email = (email or "").strip()
        self.http = ProviderHttpClient(
            self.provider_id,
            session=session,
            policy=request_policy,
            sleeper=sleeper,
        )

    def readiness(self) -> ProviderReadiness:
        if self.email:
            return ProviderReadiness(
                configured=True,
                ready=True,
                detail="Polite-pool contact email configured.",
            )
        return ProviderReadiness(
            configured=False,
            ready=True,
            detail="Ready; add a contact email for Crossref polite-pool use.",
            missing=("email",),
        )

    def descriptor(self) -> ProviderDescriptor:
        return ProviderDescriptor(
            provider_id=self.provider_id,
            display_name=self.display_name,
            api_version=self.api_version,
            capabilities=self.capabilities,
            readiness=self.readiness(),
        )

    def probe(self):
        """Check Crossref REST availability without looking up a DOI."""
        params = {"rows": 0}
        if self.email:
            params["mailto"] = self.email
        headers = {
            "User-Agent": (
                f"Evidica/{__version__} (mailto:{self.email})"
                if self.email
                else f"Evidica/{__version__}"
            )
        }
        payload, rate = self.http.get_json(
            f"{CROSSREF}/works", params=params, headers=headers)
        message = payload.get("message")
        if (not isinstance(message, Mapping)
                or not isinstance(message.get("items"), list)):
            raise ProviderResponseError(
                self.provider_id,
                "Crossref connection check returned an unexpected response.",
            )
        return rate

    def enrich(self, doi: str) -> EnrichmentResult:
        normalized_doi = normalize_identifier("doi", doi) or ""
        if not normalized_doi:
            return EnrichmentResult(
                provider=self.provider_id,
                doi="",
                status="invalid",
                error="A valid DOI is required.",
            )
        params = {"mailto": self.email} if self.email else None
        headers = {
            "User-Agent": (
                f"Evidica/{__version__} (mailto:{self.email})"
                if self.email
                else f"Evidica/{__version__}"
            )
        }
        try:
            payload, rate_limit = self.http.get_json(
                f"{CROSSREF}/works/{quote(normalized_doi, safe='')}",
                params=params,
                headers=headers,
            )
            message = payload.get("message")
            if not isinstance(message, Mapping):
                raise ProviderError(
                    self.provider_id,
                    "Crossref response is missing message.",
                )
            return EnrichmentResult(
                provider=self.provider_id,
                doi=normalized_doi,
                status="ok",
                fields=self._fields(message),
                relations=self._relations(message),
                licenses=self._licenses(message),
                raw=dict(payload),
                rate_limit=rate_limit,
            )
        except ProviderHTTPError as exc:
            return EnrichmentResult(
                provider=self.provider_id,
                doi=normalized_doi,
                status="not_found" if exc.status_code == 404 else "error",
                error=exc.message,
                retryable=exc.retryable,
            )
        except ProviderError as exc:
            return EnrichmentResult(
                provider=self.provider_id,
                doi=normalized_doi,
                status="error",
                error=exc.message,
                retryable=exc.retryable,
            )
        except Exception as exc:
            return EnrichmentResult(
                provider=self.provider_id,
                doi=normalized_doi,
                status="error",
                error=f"Unexpected Crossref enrichment failure: {exc}",
                retryable=False,
            )

    @staticmethod
    def _fields(message: Mapping[str, object]) -> dict[str, object]:
        title = message.get("title")
        title_value = str(title[0]) if isinstance(title, list) and title else str(title or "")
        container = message.get("container-title")
        journal = (
            str(container[0])
            if isinstance(container, list) and container
            else str(container or "")
        )
        authors: list[str] = []
        raw_authors = message.get("author")
        if isinstance(raw_authors, list):
            for author in raw_authors[:6]:
                if not isinstance(author, Mapping):
                    continue
                name = " ".join(
                    str(part).strip()
                    for part in (author.get("given"), author.get("family"))
                    if part
                )
                if name:
                    authors.append(name)
        year = None
        for key in ("published-print", "published-online", "issued", "created"):
            date = message.get(key)
            if not isinstance(date, Mapping):
                continue
            date_parts = date.get("date-parts")
            if isinstance(date_parts, list) and date_parts and isinstance(date_parts[0], list):
                year = parse_year(date_parts[0][0] if date_parts[0] else None)
            if year is not None:
                break
        abstract = str(message.get("abstract") or "")
        abstract = unescape(_TAG_RE.sub(" ", abstract))
        abstract = " ".join(abstract.split())
        return {
            "title": title_value.strip(),
            "authors": tuple(authors),
            "journal": journal.strip(),
            "year": year,
            "abstract": abstract,
            "publisher": str(message.get("publisher") or "").strip(),
            "type": str(message.get("type") or "").strip(),
        }

    @staticmethod
    def _relations(message: Mapping[str, object]) -> tuple[CrossrefRelation, ...]:
        output: list[CrossrefRelation] = []
        raw_relations = message.get("relation")
        if not isinstance(raw_relations, Mapping):
            return ()
        for relation_type, entries in raw_relations.items():
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, Mapping):
                    continue
                identifier = entry.get("id")
                if identifier:
                    output.append(
                        CrossrefRelation(
                            relation_type=str(relation_type),
                            identifier=str(identifier),
                            identifier_type=str(entry.get("id-type") or ""),
                            asserted_by=str(entry.get("asserted-by") or ""),
                        )
                    )
        return tuple(output)

    @staticmethod
    def _licenses(message: Mapping[str, object]) -> tuple[CrossrefLicense, ...]:
        output: list[CrossrefLicense] = []
        raw_licenses = message.get("license")
        if not isinstance(raw_licenses, list):
            return ()
        for value in raw_licenses:
            if not isinstance(value, Mapping) or not value.get("URL"):
                continue
            raw_start = value.get("start")
            if isinstance(raw_start, Mapping):
                start = raw_start.get("date-time") or raw_start.get("timestamp")
            else:
                start = raw_start
            delay = value.get("delay-in-days")
            try:
                delay = int(delay) if delay is not None else None
            except (TypeError, ValueError):
                delay = None
            output.append(
                CrossrefLicense(
                    url=str(value["URL"]),
                    start=str(start or "") or None,
                    delay_days=delay,
                    content_version=str(value.get("content-version") or "") or None,
                )
            )
        return tuple(output)
