"""OpenAlex works adapter with required API-key readiness."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Callable, Optional
import time
from urllib.parse import parse_qsl

import requests

from .base import SearchProvider
from .errors import (
    ProviderNotConfiguredError,
    ProviderQueryError,
    ProviderResponseError,
)
from .http import ProviderHttpClient, RequestPolicy
from .types import (
    CandidateBatch,
    NormalizedCandidate,
    ProviderCapabilities,
    ProviderReadiness,
    RateLimit,
)


OPENALEX = "https://api.openalex.org"
OPENALEX_NATIVE_QUERY_PARAMS = frozenset({"search", "filter", "sort"})


class OpenAlexProvider(SearchProvider):
    provider_id = "openalex"
    display_name = "OpenAlex"
    api_version = "works-v1"
    capabilities = ProviderCapabilities(
        cursor_pagination=True,
        reports_total=True,
        requires_api_key=True,
        max_page_size=100,
    )

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        email: str = "",
        session: Optional[requests.Session] = None,
        request_policy: Optional[RequestPolicy] = None,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.api_key = (api_key or "").strip() or None
        self.email = (email or "").strip()
        self.http = ProviderHttpClient(
            self.provider_id,
            session=session,
            policy=request_policy,
            sleeper=sleeper,
        )

    def readiness(self) -> ProviderReadiness:
        if not self.api_key:
            return ProviderReadiness(
                configured=False,
                ready=False,
                detail="OpenAlex API key required.",
                missing=("api_key",),
            )
        return ProviderReadiness(
            configured=True,
            ready=True,
            detail="OpenAlex API key configured.",
        )

    def probe(self) -> RateLimit | None:
        """Validate the configured key with one minimal works request."""
        if not self.api_key:
            raise ProviderNotConfiguredError(
                self.provider_id,
                "OpenAlex API key is not configured.",
            )
        params = {"per-page": 1, "api_key": self.api_key}
        if self.email:
            params["mailto"] = self.email
        payload, rate = self.http.get_json(f"{OPENALEX}/works", params=params)
        results = payload.get("results")
        meta = payload.get("meta")
        if not isinstance(results, list) or not isinstance(meta, Mapping):
            raise ProviderResponseError(
                self.provider_id,
                "OpenAlex connection check returned an unexpected response.",
            )
        return rate

    def search(self, query: str, *, limit: int = 100) -> CandidateBatch:
        query = self.validate_query(query)
        native_params = self.parse_native_query(query)
        limit = self.validate_limit(limit)
        if not self.api_key:
            raise ProviderNotConfiguredError(
                self.provider_id,
                "OpenAlex API key is not configured.",
            )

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
                    "OpenAlex repeated a cursor and could not make progress.",
                )
            seen_cursors.add(cursor)
            page_size = min(self.capabilities.max_page_size, limit - len(candidates))
            params = {
                **native_params,
                "per-page": page_size,
                "cursor": cursor,
                "api_key": self.api_key,
            }
            if self.email:
                params["mailto"] = self.email
            payload, rate = self.http.get_json(
                f"{OPENALEX}/works",
                params=params,
            )
            request_count += 1
            last_rate = rate or last_rate
            raw_results = payload.get("results")
            meta = payload.get("meta") or {}
            if not isinstance(raw_results, list) or not isinstance(meta, Mapping):
                raise ProviderResponseError(
                    self.provider_id,
                    "OpenAlex response is missing results or meta.",
                )
            if total is None:
                try:
                    total = int(meta["count"]) if meta.get("count") is not None else None
                except (TypeError, ValueError) as exc:
                    raise ProviderResponseError(
                        self.provider_id,
                        "OpenAlex result count is invalid.",
                    ) from exc

            for record in raw_results:
                if not isinstance(record, Mapping):
                    raise ProviderResponseError(
                        self.provider_id,
                        "OpenAlex result entry must be an object.",
                    )
                candidate = self.map_record(record, rank=source_rank)
                source_rank += 1
                if candidate is None:
                    raise ProviderResponseError(
                        self.provider_id,
                        f"OpenAlex result at rank {source_rank - 1} has no stable record identifier.",
                    )
                candidates.append(candidate)
                if len(candidates) >= limit:
                    break

            next_cursor = meta.get("next_cursor")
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
    def parse_native_query(cls, query: str) -> dict[str, str]:
        """Separate plain-text search from explicit OpenAlex query parameters.

        Explicit syntax is deliberately opt-in: it is recognized only when the
        query starts with one of the supported native keys. Pagination,
        credentials, and polite-pool parameters remain adapter-controlled.
        """
        if not any(
            query.startswith(f"{name}=")
            for name in OPENALEX_NATIVE_QUERY_PARAMS
        ):
            return {"search": query}

        try:
            pairs = parse_qsl(
                query,
                keep_blank_values=True,
                strict_parsing=True,
            )
        except ValueError as exc:
            raise ProviderQueryError(
                cls.provider_id,
                "OpenAlex native query syntax is malformed.",
            ) from exc

        params: dict[str, str] = {}
        for name, value in pairs:
            if not name or name not in OPENALEX_NATIVE_QUERY_PARAMS:
                raise ProviderQueryError(
                    cls.provider_id,
                    "OpenAlex native queries allow only search, filter, and sort parameters.",
                )
            if name in params:
                raise ProviderQueryError(
                    cls.provider_id,
                    f"OpenAlex native query parameter '{name}' must not be repeated.",
                )
            if not value.strip():
                raise ProviderQueryError(
                    cls.provider_id,
                    f"OpenAlex native query parameter '{name}' must not be blank.",
                )
            params[name] = value

        if "search" not in params and "filter" not in params:
            raise ProviderQueryError(
                cls.provider_id,
                "OpenAlex sort must be paired with search or filter.",
            )
        return params

    @classmethod
    def map_record(
        cls,
        record: Mapping[str, object],
        *,
        rank: int,
    ) -> Optional[NormalizedCandidate]:
        raw_id = record.get("id")
        provider_record_id = str(raw_id or "").rstrip("/").rsplit("/", 1)[-1]
        if not provider_record_id:
            return None
        raw_ids = record.get("ids")
        ids = raw_ids if isinstance(raw_ids, Mapping) else {}
        identifiers = {
            "openalex": provider_record_id,
            "pmid": ids.get("pmid"),
            "pmcid": ids.get("pmcid"),
            "doi": record.get("doi") or ids.get("doi"),
        }
        authorships = record.get("authorships")
        authors = []
        if isinstance(authorships, list):
            for authorship in authorships[:6]:
                if not isinstance(authorship, Mapping):
                    continue
                author = authorship.get("author")
                if isinstance(author, Mapping) and author.get("display_name"):
                    authors.append(str(author["display_name"]))
        primary_location = record.get("primary_location")
        source = {}
        if isinstance(primary_location, Mapping):
            candidate_source = primary_location.get("source")
            if isinstance(candidate_source, Mapping):
                source = candidate_source
        journal = str(source.get("display_name") or "")
        if not journal:
            host = record.get("host_venue")
            if isinstance(host, Mapping):
                journal = str(host.get("display_name") or "")
        return NormalizedCandidate(
            provider=cls.provider_id,
            provider_record_id=provider_record_id,
            rank=rank,
            identifiers=identifiers,
            title=str(record.get("title") or record.get("display_name") or ""),
            authors=tuple(authors),
            journal=journal,
            year=record.get("publication_year"),
            abstract=cls.abstract_from_inverted(record.get("abstract_inverted_index")),
            raw=dict(record),
        )

    @staticmethod
    def abstract_from_inverted(value) -> str:
        if not isinstance(value, Mapping):
            return ""
        slots: list[tuple[int, str]] = []
        for word, positions in value.items():
            if not isinstance(positions, list):
                continue
            for position in positions:
                try:
                    slots.append((int(position), str(word)))
                except (TypeError, ValueError):
                    continue
        slots.sort(key=lambda item: item[0])
        return " ".join(word for _, word in slots)
