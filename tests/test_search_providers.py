"""Fixture-based tests for the isolated federated provider layer."""
from __future__ import annotations

from pathlib import Path
import json

import pytest
import requests

from evidica.search import (
    CrossrefEnricher,
    EuropePMCProvider,
    OpenAlexProvider,
    ProviderNotConfiguredError,
    ProviderQueryError,
    ProviderRateLimitError,
    ProviderRegistry,
    ProviderResponseError,
    ProviderTransportError,
    PubMedProvider,
    RequestPolicy,
    UnknownProviderError,
    build_default_registry,
    normalize_identifier,
)


FIXTURES = Path(__file__).parent / "fixtures" / "search"


def load_json(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def load_text(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeResponse:
    def __init__(self, *, payload=None, text="", status=200, headers=None, json_error=None):
        self._payload = payload
        self.text = text
        self.status_code = status
        self.headers = headers or {}
        self._json_error = json_error

    def json(self):
        if self._json_error:
            raise self._json_error
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        if not self.responses:
            raise AssertionError(f"Unexpected HTTP call: {method} {url}")
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


def test_identifier_normalization_is_shared_across_providers():
    assert normalize_identifier("doi", "https://doi.org/10.1000/ABC") == "10.1000/abc"
    assert normalize_identifier("pmid", "https://pubmed.ncbi.nlm.nih.gov/29029897") == "29029897"
    assert normalize_identifier("pmcid", "7654321") == "PMC7654321"
    assert normalize_identifier("pmcid", "https://example.test/articles/PMC7654321/") == "PMC7654321"
    assert normalize_identifier("openalex", "https://openalex.org/w2755950973") == "W2755950973"


def test_registry_descriptors_have_stable_ids_and_never_return_secrets():
    registry = build_default_registry(
        email="contact@example.com",
        ncbi_api_key="ncbi-secret",
        openalex_api_key="oa-secret",
        session=FakeSession([]),
    )
    descriptors = registry.descriptors()
    assert [value["id"] for value in descriptors] == ["pubmed", "openalex", "europepmc"]
    assert all("api_key" not in value for value in descriptors)
    assert descriptors[1]["configured"] is True
    assert descriptors[1]["capabilities"]["requires_api_key"] is True
    assert "secret" not in json.dumps(descriptors)


def test_lightweight_connection_probes_validate_provider_shapes_without_search_writes():
    pubmed_session = FakeSession([FakeResponse(payload={
        "esearchresult": {"count": "39000000", "idlist": []},
    })])
    pubmed_rate = PubMedProvider(
        email="contact@example.com",
        api_key="ncbi-key",
        session=pubmed_session,
    ).probe()
    assert pubmed_rate is None
    assert pubmed_session.calls[0]["params"]["retmax"] == 0
    assert "efetch" not in pubmed_session.calls[0]["url"]

    openalex_session = FakeSession([FakeResponse(payload={
        "meta": {"count": 1},
        "results": [{"id": "https://openalex.org/W1"}],
    })])
    OpenAlexProvider(
        api_key="oa-key",
        email="contact@example.com",
        session=openalex_session,
    ).probe()
    assert openalex_session.calls[0]["params"]["per-page"] == 1

    europepmc_session = FakeSession([FakeResponse(payload={
        "hitCount": 0,
        "resultList": {"result": []},
    })])
    EuropePMCProvider(session=europepmc_session).probe()
    assert europepmc_session.calls[0]["params"] == {
        "query": "EXT_ID:0",
        "format": "json",
        "resultType": "lite",
        "pageSize": 1,
    }

    crossref_session = FakeSession([FakeResponse(payload={
        "status": "ok",
        "message": {"total-results": 100, "items": []},
    })])
    CrossrefEnricher(
        email="contact@example.com", session=crossref_session).probe()
    assert crossref_session.calls[0]["params"]["rows"] == 0


def test_connection_probes_raise_typed_errors_for_setup_and_malformed_payloads():
    missing_key_session = FakeSession([])
    with pytest.raises(ProviderNotConfiguredError):
        OpenAlexProvider(api_key=None, session=missing_key_session).probe()
    assert missing_key_session.calls == []

    malformed = FakeSession([FakeResponse(payload={"unexpected": True})])
    with pytest.raises(ProviderResponseError, match="connection check"):
        PubMedProvider(session=malformed).probe()


def test_registry_rejects_unknown_or_duplicate_providers():
    registry = ProviderRegistry([EuropePMCProvider(session=FakeSession([]))])
    with pytest.raises(UnknownProviderError) as error:
        registry.get("scopus")
    assert error.value.code == "unknown_provider"
    with pytest.raises(ValueError):
        registry.register(EuropePMCProvider(session=FakeSession([])))


def test_pubmed_maps_and_pages_esearch_then_preserves_efetch_xml():
    session = FakeSession(
        [
            FakeResponse(payload=load_json("pubmed_esearch_page1.json")),
            FakeResponse(payload=load_json("pubmed_esearch_page2.json")),
            FakeResponse(text=load_text("pubmed_efetch.xml")),
        ]
    )
    provider = PubMedProvider(
        email="contact@example.com",
        api_key="ncbi-key",
        session=session,
    )
    batch = provider.search("tricuspid repair", limit=3)

    assert batch.provider == "pubmed"
    assert batch.total == 3 and batch.complete is True and batch.next_cursor is None
    assert batch.request_count == 3
    assert [candidate.provider_record_id for candidate in batch.candidates] == [
        "29029897",
        "30000002",
        "30000003",
    ]
    first = batch.candidates[0]
    assert first.rank == 1
    assert first.title == "Tricuspid valve repair outcomes"
    assert first.authors == ("Wang TKM", "Griffin BP")
    assert first.identifiers == {
        "pmid": "29029897",
        "doi": "10.1016/j.jacc.2017.09.001",
        "pmcid": "PMC7654321",
    }
    assert first.abstract == "Repair improved survival."
    assert "<PubmedArticle>" in first.raw["xml"]
    assert batch.candidates[1].year == 2019
    assert batch.candidates[1].authors == ("Evidence Group",)
    assert batch.candidates[1].doi == "10.1000/second"
    assert session.calls[1]["params"]["retstart"] == 2
    assert session.calls[2]["params"]["id"] == "29029897,30000002,30000003"
    assert all(call["params"]["api_key"] == "ncbi-key" for call in session.calls)


def test_pubmed_malformed_payloads_are_explicit_failures_not_zero_results():
    missing_ids = FakeSession([FakeResponse(payload={"esearchresult": {"count": "1"}})])
    with pytest.raises(ProviderResponseError):
        PubMedProvider(session=missing_ids).search("query")

    malformed_xml = FakeSession(
        [
            FakeResponse(payload={"esearchresult": {"count": "1", "idlist": ["1"]}}),
            FakeResponse(text="<PubmedArticleSet><broken>"),
        ]
    )
    with pytest.raises(ProviderResponseError) as error:
        PubMedProvider(session=malformed_xml).search("query", limit=1)
    assert error.value.code == "invalid_response"


def test_pubmed_efetch_must_return_every_requested_pmid():
    xml = """\
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <PMID>1</PMID>
      <Article><ArticleTitle>Returned article</ArticleTitle></Article>
    </MedlineCitation>
  </PubmedArticle>
</PubmedArticleSet>
"""
    session = FakeSession(
        [
            FakeResponse(
                payload={
                    "esearchresult": {
                        "count": "2",
                        "idlist": ["1", "2"],
                    }
                }
            ),
            FakeResponse(text=xml),
        ]
    )

    with pytest.raises(ProviderResponseError, match=r"omitted requested PMID\(s\): 2"):
        PubMedProvider(session=session).search("query", limit=2)


def test_openalex_requires_a_key_before_making_a_request():
    session = FakeSession([])
    provider = OpenAlexProvider(api_key=None, session=session)
    assert provider.readiness().ready is False
    assert provider.readiness().missing == ("api_key",)
    with pytest.raises(ProviderNotConfiguredError) as error:
        provider.search("tricuspid")
    assert error.value.code == "not_configured"
    assert session.calls == []


def test_openalex_maps_cursor_pages_raw_payload_and_rate_budget_headers():
    page1 = load_json("openalex_page1.json")
    page2 = load_json("openalex_page2.json")
    session = FakeSession(
        [
            FakeResponse(
                payload=page1,
                headers={
                    "X-RateLimit-Limit": "100000",
                    "X-RateLimit-Remaining": "99998",
                    "X-API-Budget-Usage": "2",
                },
            ),
            FakeResponse(payload=page2),
        ]
    )
    provider = OpenAlexProvider(
        api_key="oa-key",
        email="contact@example.com",
        session=session,
    )
    batch = provider.search("tricuspid", limit=2)

    assert batch.total == 2 and batch.complete is True and batch.next_cursor is None
    assert [candidate.rank for candidate in batch.candidates] == [1, 2]
    first = batch.candidates[0]
    assert first.provider_record_id == "W2755950973"
    assert first.identifiers == {
        "openalex": "W2755950973",
        "pmid": "29029897",
        "pmcid": "PMC7654321",
        "doi": "10.1016/j.jacc.2017.09.001",
    }
    assert first.authors_text == "Wang TKM, Griffin BP"
    assert first.journal == "J Am Coll Cardiol"
    assert first.abstract == "Repair improved survival"
    assert first.raw == page1["results"][0]
    assert first.to_paper_mapping()["authors"] == "Wang TKM, Griffin BP"
    assert first.to_paper_mapping()["doi"] == "10.1016/j.jacc.2017.09.001"
    assert batch.rate_limit.limit == 100000
    assert batch.rate_limit.remaining == 99998
    assert batch.rate_limit.headers["x-api-budget-usage"] == "2"
    assert session.calls[0]["params"]["cursor"] == "*"
    assert session.calls[1]["params"]["cursor"] == "cursor-2"
    assert all(call["params"]["api_key"] == "oa-key" for call in session.calls)


def test_openalex_plain_text_remains_one_search_parameter():
    query = "heart failure &filter=publication_year:2024"
    session = FakeSession(
        [FakeResponse(payload={"meta": {"count": 0}, "results": []})]
    )

    OpenAlexProvider(api_key="oa-key", session=session).search(query, limit=7)

    params = session.calls[0]["params"]
    assert params["search"] == query
    assert "filter" not in params and "sort" not in params
    assert params["api_key"] == "oa-key"
    assert params["cursor"] == "*" and params["per-page"] == 7


def test_openalex_explicit_query_allows_only_native_search_filter_and_sort():
    session = FakeSession(
        [FakeResponse(payload={"meta": {"count": 0}, "results": []})]
    )
    query = (
        "sort=cited_by_count%3Adesc&filter=publication_year%3A2024"
        "&search=heart+failure"
    )

    OpenAlexProvider(
        api_key="oa-key",
        email="contact@example.com",
        session=session,
    ).search(query, limit=3)

    assert session.calls[0]["params"] == {
        "filter": "publication_year:2024",
        "search": "heart failure",
        "sort": "cited_by_count:desc",
        "per-page": 3,
        "cursor": "*",
        "api_key": "oa-key",
        "mailto": "contact@example.com",
    }


@pytest.mark.parametrize(
    "query",
    [
        "search=heart&api_key=attacker",
        "filter=publication_year:2024&cursor=attacker",
        "search=heart&per-page=999",
        "search=heart&mailto=attacker@example.com",
        "search=heart&unknown=value",
    ],
)
def test_openalex_explicit_query_cannot_inject_controlled_or_unknown_params(query):
    session = FakeSession([])

    with pytest.raises(ProviderQueryError, match="allow only"):
        OpenAlexProvider(api_key="oa-key", session=session).search(query)

    assert session.calls == []


@pytest.mark.parametrize(
    "query",
    [
        "search=",
        "filter=",
        "search=heart&search=failure",
        "sort=cited_by_count:desc",
        "search=heart&",
    ],
)
def test_openalex_explicit_query_rejects_blank_duplicate_sort_only_and_malformed(query):
    session = FakeSession([])

    with pytest.raises(ProviderQueryError):
        OpenAlexProvider(api_key="oa-key", session=session).search(query)

    assert session.calls == []


def test_openalex_429_and_transport_retries_are_bounded_and_injectable():
    sleeps = []
    session = FakeSession(
        [
            FakeResponse(status=429, headers={"Retry-After": "99"}),
            requests.ConnectionError("temporary disconnect"),
            FakeResponse(payload={"meta": {"count": 0}, "results": []}),
        ]
    )
    policy = RequestPolicy(max_attempts=3, backoff_seconds=0.01, max_backoff_seconds=0.05)
    batch = OpenAlexProvider(
        api_key="oa-key",
        session=session,
        request_policy=policy,
        sleeper=sleeps.append,
    ).search("query")
    assert batch.candidates == [] and batch.total == 0
    assert sleeps == [0.05, 0.02]

    exhausted = FakeSession([FakeResponse(status=429), FakeResponse(status=429)])
    with pytest.raises(ProviderRateLimitError) as error:
        OpenAlexProvider(
            api_key="oa-key",
            session=exhausted,
            request_policy=RequestPolicy(max_attempts=2, backoff_seconds=0),
            sleeper=lambda _: None,
        ).search("query")
    assert error.value.retryable is True and error.value.status_code == 429


def test_transport_error_redacts_credential_bearing_request_details():
    secret = "openalex-secret-must-not-reach-ledger"
    session = FakeSession([
        requests.ConnectionError(
            f"failed URL https://api.openalex.org/works?api_key={secret}")
    ])
    provider = OpenAlexProvider(
        api_key=secret,
        session=session,
        request_policy=RequestPolicy(max_attempts=1),
    )

    with pytest.raises(ProviderTransportError) as error:
        provider.search("query", limit=1)

    assert secret not in str(error.value)
    assert "api_key" not in str(error.value)


def test_openalex_malformed_json_is_an_explicit_response_error():
    session = FakeSession([FakeResponse(json_error=ValueError("bad json"))])
    with pytest.raises(ProviderResponseError):
        OpenAlexProvider(api_key="oa-key", session=session).search("query")


def test_openalex_unmappable_result_is_an_explicit_response_error():
    session = FakeSession(
        [
            FakeResponse(
                payload={
                    "meta": {"count": 1},
                    "results": [{"id": "", "title": "Missing identifier"}],
                }
            )
        ]
    )

    with pytest.raises(ProviderResponseError, match="no stable record identifier"):
        OpenAlexProvider(api_key="oa-key", session=session).search("query")


def test_europepmc_maps_core_results_and_cursor_pages():
    first_page = load_json("europepmc_page1.json")
    second_page = load_json("europepmc_page2.json")
    session = FakeSession(
        [FakeResponse(payload=first_page), FakeResponse(payload=second_page)]
    )
    batch = EuropePMCProvider(session=session).search("tricuspid", limit=2)

    assert batch.total == 2 and batch.complete is True
    first, second = batch.candidates
    assert first.provider_record_id == "MED:29029897"
    assert first.identifiers == {
        "europepmc": "MED:29029897",
        "pmid": "29029897",
        "pmcid": "PMC7654321",
        "doi": "10.1016/j.jacc.2017.09.001",
    }
    assert first.authors == ("Wang TKM", "Griffin BP")
    assert first.raw == first_page["resultList"]["result"][0]
    assert second.provider_record_id == "PMC:PMC9999999"
    assert second.pmid is None and second.pmcid == "PMC9999999"
    assert second.rank == 2 and second.year == 2022
    assert session.calls[0]["params"]["resultType"] == "core"
    assert session.calls[0]["params"]["cursorMark"] == "*"
    assert session.calls[1]["params"]["cursorMark"] == "AoIIP-2"


def test_europepmc_repeated_cursor_and_malformed_result_are_errors():
    repeated = load_json("europepmc_page1.json")
    session = FakeSession([FakeResponse(payload=repeated), FakeResponse(payload=repeated)])
    with pytest.raises(ProviderResponseError, match="repeated a cursor"):
        EuropePMCProvider(session=session).search("query", limit=3)

    malformed = FakeSession([FakeResponse(payload={"hitCount": 1, "resultList": {}})])
    with pytest.raises(ProviderResponseError):
        EuropePMCProvider(session=malformed).search("query")


def test_europepmc_unmappable_result_is_an_explicit_response_error():
    session = FakeSession(
        [
            FakeResponse(
                payload={
                    "hitCount": 1,
                    "resultList": {"result": [{"title": "Missing identifier"}]},
                }
            )
        ]
    )

    with pytest.raises(ProviderResponseError, match="no stable record identifier"):
        EuropePMCProvider(session=session).search("query")


def test_crossref_enrichment_is_singleton_polite_and_fill_only():
    payload = load_json("crossref_work.json")
    session = FakeSession([FakeResponse(payload=payload)])
    result = CrossrefEnricher(
        email="contact@example.com",
        session=session,
    ).enrich("https://doi.org/10.1000/XYZ")

    assert result.ok and result.doi == "10.1000/xyz"
    assert result.fields["title"] == "A Crossref title"
    assert result.fields["authors"] == ("Ada Lovelace",)
    assert result.fields["journal"] == "Evidence Journal"
    assert result.fields["year"] == 2020
    assert result.fields["abstract"] == "Structured & preserved."
    assert result.relations[0].relation_type == "is-preprint-of"
    assert result.relations[0].identifier == "10.1000/FINAL"
    assert result.licenses[0].delay_days == 0
    assert result.licenses[0].content_version == "vor"
    assert result.licenses[0].start == "2020-05-01T00:00:00Z"
    assert result.raw == payload
    assert result.fill_missing({"title": "Verified title", "journal": ""})["journal"] == "Evidence Journal"
    assert "title" not in result.fill_missing({"title": "Verified title"})
    assert session.calls[0]["url"].endswith("/10.1000%2Fxyz")
    assert session.calls[0]["params"] == {"mailto": "contact@example.com"}
    assert "mailto:contact@example.com" in session.calls[0]["headers"]["User-Agent"]


def test_crossref_failures_are_nonblocking_results():
    not_found = CrossrefEnricher(
        session=FakeSession([FakeResponse(status=404)])
    ).enrich("10.1000/missing")
    assert not_found.status == "not_found" and not_found.ok is False

    malformed = CrossrefEnricher(
        session=FakeSession([FakeResponse(payload={"status": "ok"})])
    ).enrich("10.1000/bad")
    assert malformed.status == "error" and "missing message" in malformed.error

    invalid = CrossrefEnricher(session=FakeSession([])).enrich("")
    assert invalid.status == "invalid" and invalid.error
