"""PubMed adapter using NCBI ESearch + EFetch."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Callable, Optional
import time
import xml.etree.ElementTree as ET

import requests

from .base import SearchProvider
from .errors import ProviderResponseError
from .http import ProviderHttpClient, RequestPolicy
from .types import (
    CandidateBatch,
    NormalizedCandidate,
    ProviderCapabilities,
    ProviderReadiness,
    RateLimit,
)
from ..util import parse_year


EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"


def _element_text(element) -> str:
    if element is None:
        return ""
    return "".join(element.itertext()).strip()


class PubMedProvider(SearchProvider):
    provider_id = "pubmed"
    display_name = "PubMed"
    api_version = "NCBI E-utilities"
    capabilities = ProviderCapabilities(
        cursor_pagination=False,
        reports_total=True,
        requires_api_key=False,
        max_page_size=200,
    )

    def __init__(
        self,
        *,
        email: str = "",
        api_key: Optional[str] = None,
        session: Optional[requests.Session] = None,
        request_policy: Optional[RequestPolicy] = None,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.email = (email or "").strip()
        self.api_key = (api_key or "").strip() or None
        self.http = ProviderHttpClient(
            self.provider_id,
            session=session,
            policy=request_policy,
            sleeper=sleeper,
        )

    def readiness(self) -> ProviderReadiness:
        if self.email:
            detail = "Ready; NCBI API key configured." if self.api_key else "Ready; NCBI API key is optional."
            return ProviderReadiness(configured=True, ready=True, detail=detail)
        return ProviderReadiness(
            configured=False,
            ready=True,
            detail="Ready for light use; add a contact email for NCBI polite usage.",
            missing=("email",),
        )

    def probe(self) -> RateLimit | None:
        """Check NCBI ESearch without fetching or persisting any records."""
        payload, rate = self.http.get_json(
            f"{EUTILS}/esearch.fcgi",
            params=self._params({
                "db": "pubmed",
                "term": "all[sb]",
                "retmax": 0,
                "retmode": "json",
            }),
        )
        result = payload.get("esearchresult")
        if not isinstance(result, Mapping) or result.get("count") is None:
            raise ProviderResponseError(
                self.provider_id,
                "NCBI connection check returned an unexpected response.",
            )
        try:
            int(result["count"])
        except (TypeError, ValueError) as exc:
            raise ProviderResponseError(
                self.provider_id,
                "NCBI connection check returned an invalid count.",
            ) from exc
        return rate

    def _params(self, values: Mapping[str, object]) -> dict[str, object]:
        params: dict[str, object] = {"tool": "Evidica", **values}
        if self.email:
            params["email"] = self.email
        if self.api_key:
            params["api_key"] = self.api_key
        return params

    def search(self, query: str, *, limit: int = 100) -> CandidateBatch:
        query = self.validate_query(query)
        limit = self.validate_limit(limit)
        ids: list[str] = []
        total: Optional[int] = None
        offset = 0
        request_count = 0
        last_rate: Optional[RateLimit] = None

        while len(ids) < limit:
            page_size = min(self.capabilities.max_page_size, limit - len(ids))
            payload, rate = self.http.get_json(
                f"{EUTILS}/esearch.fcgi",
                params=self._params(
                    {
                        "db": "pubmed",
                        "term": query,
                        "retstart": offset,
                        "retmax": page_size,
                        "retmode": "json",
                    }
                ),
            )
            request_count += 1
            last_rate = rate or last_rate
            result = payload.get("esearchresult")
            if not isinstance(result, Mapping):
                raise ProviderResponseError(
                    self.provider_id,
                    "NCBI ESearch response is missing esearchresult.",
                )
            if result.get("error") or result.get("ERROR"):
                raise ProviderResponseError(
                    self.provider_id,
                    f"NCBI rejected the query: {result.get('error') or result.get('ERROR')}",
                )
            raw_ids = result.get("idlist")
            if not isinstance(raw_ids, list):
                raise ProviderResponseError(
                    self.provider_id,
                    "NCBI ESearch response is missing idlist.",
                )
            try:
                total = int(result.get("count", len(raw_ids)))
            except (TypeError, ValueError) as exc:
                raise ProviderResponseError(
                    self.provider_id,
                    "NCBI ESearch count is invalid.",
                ) from exc

            page_ids = [str(value).strip() for value in raw_ids if str(value).strip()]
            ids.extend(page_ids[: limit - len(ids)])
            offset += len(raw_ids)
            if not raw_ids or offset >= total:
                break

        candidates: list[NormalizedCandidate] = []
        rank_by_id = {pmid: rank for rank, pmid in enumerate(ids, start=1)}
        for start in range(0, len(ids), 200):
            batch_ids = ids[start : start + 200]
            xml, rate = self.http.get_text(
                f"{EUTILS}/efetch.fcgi",
                params=self._params(
                    {
                        "db": "pubmed",
                        "id": ",".join(batch_ids),
                        "retmode": "xml",
                    }
                ),
            )
            request_count += 1
            last_rate = rate or last_rate
            parsed = self.parse_xml(xml, rank_by_id=rank_by_id)
            by_id = {candidate.provider_record_id: candidate for candidate in parsed}
            missing_ids = [pmid for pmid in batch_ids if pmid not in by_id]
            if missing_ids:
                preview = ", ".join(missing_ids[:5])
                suffix = "..." if len(missing_ids) > 5 else ""
                raise ProviderResponseError(
                    self.provider_id,
                    f"NCBI EFetch omitted requested PMID(s): {preview}{suffix}.",
                )
            candidates.extend(by_id[pmid] for pmid in batch_ids)

        next_cursor = str(offset) if total is not None and offset < total else None
        return CandidateBatch(
            provider=self.provider_id,
            query=query,
            candidates=candidates[:limit],
            total=total,
            next_cursor=next_cursor,
            complete=next_cursor is None,
            request_count=request_count,
            rate_limit=last_rate,
            api_version=self.api_version,
        )

    def parse_xml(
        self,
        xml: str,
        *,
        rank_by_id: Optional[Mapping[str, int]] = None,
    ) -> list[NormalizedCandidate]:
        try:
            root = ET.fromstring(xml)
        except ET.ParseError as exc:
            raise ProviderResponseError(
                self.provider_id,
                "NCBI EFetch returned malformed XML.",
            ) from exc

        candidates: list[NormalizedCandidate] = []
        for fallback_rank, article in enumerate(root.findall(".//PubmedArticle"), start=1):
            pmid = _element_text(article.find(".//MedlineCitation/PMID"))
            if not pmid:
                continue
            identifiers = {"pmid": pmid}
            for identifier in article.findall(".//PubmedData/ArticleIdList/ArticleId"):
                id_type = (identifier.get("IdType") or "").lower()
                value = _element_text(identifier)
                if id_type == "doi" and value:
                    identifiers["doi"] = value
                elif id_type in {"pmc", "pmcid"} and value:
                    identifiers["pmcid"] = value
            if "doi" not in identifiers:
                for location_id in article.findall(".//Article/ELocationID"):
                    if (location_id.get("EIdType") or "").lower() == "doi":
                        value = _element_text(location_id)
                        if value:
                            identifiers["doi"] = value
                            break

            title = _element_text(article.find(".//MedlineCitation/Article/ArticleTitle"))
            journal = _element_text(article.find(".//MedlineCitation/Article/Journal/Title"))
            pub_date = article.find(".//MedlineCitation/Article/Journal/JournalIssue/PubDate")
            year = parse_year(
                _element_text(pub_date.find("Year")) if pub_date is not None else None
            )
            if year is None and pub_date is not None:
                year = parse_year(_element_text(pub_date.find("MedlineDate")))
            abstract_parts = [
                _element_text(value)
                for value in article.findall(".//MedlineCitation/Article/Abstract/AbstractText")
            ]
            abstract = " ".join(part for part in abstract_parts if part)
            authors: list[str] = []
            for author in article.findall(".//MedlineCitation/Article/AuthorList/Author")[:6]:
                last = _element_text(author.find("LastName"))
                initials = _element_text(author.find("Initials"))
                collective = _element_text(author.find("CollectiveName"))
                name = " ".join(part for part in (last, initials) if part) or collective
                if name:
                    authors.append(name)

            candidates.append(
                NormalizedCandidate(
                    provider=self.provider_id,
                    provider_record_id=pmid,
                    rank=(rank_by_id or {}).get(pmid, fallback_rank),
                    identifiers=identifiers,
                    title=title,
                    authors=tuple(authors),
                    journal=journal,
                    year=year,
                    abstract=abstract,
                    raw={"xml": ET.tostring(article, encoding="unicode")},
                )
            )
        return candidates
