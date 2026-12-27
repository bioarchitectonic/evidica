"""Europe PMC core-result adapter using cursorMark pagination."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Callable, Optional
import time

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


EUROPE_PMC_SEARCH = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"


class EuropePMCProvider(SearchProvider):
    provider_id = "europepmc"
    display_name = "Europe PMC"
    api_version = "REST v6"
    capabilities = ProviderCapabilities(
        cursor_pagination=True,
        reports_total=True,
        requires_api_key=False,
        max_page_size=1000,
    )

    def __init__(
        self,
        *,
        session: Optional[requests.Session] = None,
        request_policy: Optional[RequestPolicy] = None,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.http = ProviderHttpClient(
            self.provider_id,
            session=session,
            policy=request_policy,
            sleeper=sleeper,
        )

    def readiness(self) -> ProviderReadiness:
        return ProviderReadiness(
            configured=True,
            ready=True,
            detail="No API key required.",
        )

    def probe(self) -> RateLimit | None:
        """Check the REST search endpoint with a one-row, no-write request."""
        payload, rate = self.http.get_json(
            EUROPE_PMC_SEARCH,
            params={
                "query": "EXT_ID:0",
                "format": "json",
                "resultType": "lite",
                "pageSize": 1,
            },
        )
        result_list = payload.get("resultList")
        if (not isinstance(result_list, Mapping)
                or not isinstance(result_list.get("result"), list)
                or payload.get("hitCount") is None):
            raise ProviderResponseError(
                self.provider_id,
                "Europe PMC connection check returned an unexpected response.",
            )
        try:
            int(payload["hitCount"])
        except (TypeError, ValueError) as exc:
            raise ProviderResponseError(
                self.provider_id,
                "Europe PMC connection check returned an invalid count.",
            ) from exc
        return rate

    def search(self, query: str, *, limit: int = 100) -> CandidateBatch:
        query = self.validate_query(query)
        limit = self.validate_limit(limit)
        candidates: list[NormalizedCandidate] = []
        cursor = "*"
        total: Optional[int] = None
        source_rank = 1
        request_count = 0
        last_rate: Optional[RateLimit] = None
        seen_cursors: set[str] = set()

        while len(candidates) < limit:
            if cursor in seen_cursors:
                raise ProviderResponseError(
                    self.provider_id,
                    "Europe PMC repeated a cursor and could not make progress.",
                )
            seen_cursors.add(cursor)
            payload, rate = self.http.get_json(
                EUROPE_PMC_SEARCH,
                params={
                    "query": query,
                    "format": "json",
                    "resultType": "core",
                    "pageSize": min(
                        self.capabilities.max_page_size,
                        limit - len(candidates),
                    ),
                    "cursorMark": cursor,
                },
            )
            request_count += 1
            last_rate = rate or last_rate
            result_list = payload.get("resultList")
            if not isinstance(result_list, Mapping):
                raise ProviderResponseError(
                    self.provider_id,
                    "Europe PMC response is missing resultList.",
                )
            raw_results = result_list.get("result")
            if not isinstance(raw_results, list):
                raise ProviderResponseError(
                    self.provider_id,
                    "Europe PMC response is missing resultList.result.",
                )
            if total is None:
                try:
                    total = int(payload["hitCount"]) if payload.get("hitCount") is not None else None
                except (TypeError, ValueError) as exc:
                    raise ProviderResponseError(
                        self.provider_id,
                        "Europe PMC hitCount is invalid.",
                    ) from exc

            for record in raw_results:
                if not isinstance(record, Mapping):
                    raise ProviderResponseError(
                        self.provider_id,
                        "Europe PMC result entry must be an object.",
                    )
                candidate = self.map_record(record, rank=source_rank)
                source_rank += 1
                if candidate is None:
                    raise ProviderResponseError(
                        self.provider_id,
                        f"Europe PMC result at rank {source_rank - 1} has no stable record identifier.",
                    )
                candidates.append(candidate)
                if len(candidates) >= limit:
                    break

            next_cursor = payload.get("nextCursorMark")
            if not raw_results or not next_cursor:
                cursor = ""
                break
            cursor = str(next_cursor)

        next_cursor = cursor or None
        if total is not None and source_rank - 1 >= total:
            next_cursor = None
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

    @classmethod
    def map_record(
        cls,
        record: Mapping[str, object],
        *,
        rank: int,
    ) -> Optional[NormalizedCandidate]:
        source = str(record.get("source") or "").strip().upper()
        record_id = str(
            record.get("id")
            or record.get("pmid")
            or record.get("pmcid")
            or record.get("doi")
            or ""
        ).strip()
        if not record_id:
            return None
        provider_record_id = f"{source}:{record_id}" if source else record_id
        identifiers = {
            "europepmc": provider_record_id,
            "pmid": record.get("pmid"),
            "pmcid": record.get("pmcid"),
            "doi": record.get("doi"),
        }
        authors: list[str] = []
        author_list = record.get("authorList")
        raw_authors = author_list.get("author") if isinstance(author_list, Mapping) else None
        if isinstance(raw_authors, list):
            for author in raw_authors[:6]:
                if not isinstance(author, Mapping):
                    continue
                name = author.get("fullName") or " ".join(
                    str(part).strip()
                    for part in (author.get("firstName"), author.get("lastName"))
                    if part
                )
                if not name:
                    name = author.get("collectiveName")
                if name:
                    authors.append(str(name))
        if not authors and record.get("authorString"):
            authors = [
                value.strip()
                for value in str(record["authorString"]).split(",")[:6]
                if value.strip()
            ]

        journal = str(record.get("journalTitle") or "")
        journal_info = record.get("journalInfo")
        if isinstance(journal_info, Mapping):
            journal_record = journal_info.get("journal")
            if isinstance(journal_record, Mapping):
                journal = str(
                    journal_record.get("title")
                    or journal_record.get("medlineAbbreviation")
                    or journal
                )
        return NormalizedCandidate(
            provider=cls.provider_id,
            provider_record_id=provider_record_id,
            rank=rank,
            identifiers=identifiers,
            title=str(record.get("title") or ""),
            authors=tuple(authors),
            journal=journal,
            year=record.get("pubYear") or record.get("firstPublicationDate"),
            abstract=str(record.get("abstractText") or ""),
            raw=dict(record),
        )
