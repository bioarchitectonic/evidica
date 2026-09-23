"""Federated run orchestration: deterministic identity, partials and review."""
import time

import pytest

from evidica import settings
from evidica.db import Database
from evidica.models import Paper
from evidica.search import (
    CandidateBatch,
    EnrichmentResult,
    NormalizedCandidate,
    ProviderCapabilities,
    ProviderReadiness,
    ProviderRegistry,
    RateLimit,
    ProviderTransportError,
    SearchProvider,
)
from evidica.stages.search import SearchStage


class FakeProvider(SearchProvider):
    api_version = "fixture-v1"
    capabilities = ProviderCapabilities(reports_total=True)

    def __init__(self, provider_id, candidates=(), *, delay=0, failure=None,
                 batch_provider=None, request_count=0, rate_limit=None):
        self.provider_id = provider_id
        self.display_name = provider_id.title()
        self.candidates = list(candidates)
        self.delay = delay
        self.failure = failure
        self.batch_provider = batch_provider
        self.request_count = request_count
        self.rate_limit = rate_limit

    def readiness(self):
        return ProviderReadiness(configured=True, ready=True, detail="fixture")

    def search(self, query, *, limit=100):
        self.validate_query(query)
        self.validate_limit(limit)
        if self.delay:
            time.sleep(self.delay)
        if self.failure:
            raise self.failure
        values = self.candidates[:limit]
        return CandidateBatch(provider=self.batch_provider or self.provider_id,
                              query=query,
                              candidates=values, total=len(values),
                              request_count=self.request_count,
                              rate_limit=self.rate_limit,
                              api_version=self.api_version)


@pytest.fixture(autouse=True)
def _provider_settings():
    settings.save({"search_provider_enabled": {
        "pubmed": True, "openalex": True, "europepmc": True,
        "crossref": False,
    }})
    yield
    settings.save({"search_provider_enabled": {
        "pubmed": True, "openalex": False, "europepmc": True,
        "crossref": True,
    }})


def _db(tmp_path):
    db = Database(path=str(tmp_path / "coverage.db"))
    db.init()
    return db


def _stage(db, *providers):
    registry = ProviderRegistry(providers)
    return SearchStage(db, registry_factory=lambda: registry)


def _save_plan(stage, provider_ids, stream="s1"):
    return stage.save_plan([
        {"provider": provider, "query": f"{provider} native query",
         "enabled": True, "limit": 20}
        for provider in provider_ids
    ], stream=stream)


def test_parallel_fetch_commits_pubmed_first_and_collapses_exact_doi(tmp_path):
    db = _db(tmp_path)
    pubmed = FakeProvider("pubmed", [NormalizedCandidate(
        provider="pubmed", provider_record_id="12345678", rank=4,
        identifiers={"pmid": "12345678", "doi": "10.1000/example"},
        title="PubMed canonical title", authors=("Han JP",),
        journal="PubMed Journal", year=2024)], delay=0.04)
    europe = FakeProvider("europepmc", [NormalizedCandidate(
        provider="europepmc", provider_record_id="MED:12345678", rank=2,
        identifiers={"pmid": "12345678", "pmcid": "PMC99",
                     "doi": "https://doi.org/10.1000/EXAMPLE",
                     "europepmc": "MED:12345678"},
        title="Europe PMC title", authors=("Han JP",), year=2023)], delay=0.01)
    openalex = FakeProvider("openalex", [NormalizedCandidate(
        provider="openalex", provider_record_id="W42", rank=9,
        identifiers={"openalex": "W42", "doi": "10.1000/example"},
        title="OpenAlex title", authors=("Han Jeong-Pyo",), year=2022)])
    stage = _stage(db, pubmed, europe, openalex)
    _save_plan(stage, ["openalex", "europepmc", "pubmed"])

    run = stage.start_run(stream="s1", background=False)

    assert run["status"] == "completed"
    assert run["counts"] == {
        "raw_hits": 3, "unique_papers": 1, "overlap": 1,
        "collapsed_duplicates": 2,
        "pending_review": 0, "conflicts": 0, "new": 1, "existing": 0,
    }
    # Fetch completion order was OpenAlex -> Europe PMC -> PubMed, but the
    # coordinator deterministically commits the PMID-bearing source first.
    assert [row["pmid"] for row in db.list()] == ["12345678"]
    paper = db.get("12345678", enrich=True)
    assert paper["title"] == "PubMed canonical title"
    assert paper["stream"] == "s1"
    assert paper["identifiers"]["doi"] == ["10.1000/example"]
    assert paper["identifiers"]["openalex"] == ["W42"]
    assert set(paper["sources"]) >= {"pubmed", "europepmc", "openalex"}
    assert db.metadata_sources_for("12345678")["title"]["source"] == "pubmed"
    ledger = stage.export_run(run["run_id"])
    ranks = {(hit["provider"], hit["original_rank"])
             for hit in ledger["run"]["hits"]}
    assert ranks == {("pubmed", 4), ("europepmc", 2), ("openalex", 9)}


def test_europepmc_establishes_pmid_before_doi_only_openalex(tmp_path):
    db = _db(tmp_path)
    europe = FakeProvider("europepmc", [NormalizedCandidate(
        provider="europepmc", provider_record_id="MED:76543210", rank=2,
        identifiers={"pmid": "76543210", "doi": "10.1000/shared",
                     "europepmc": "MED:76543210"},
        title="Europe PMC PMID-bearing record")], delay=0.03)
    openalex = FakeProvider("openalex", [NormalizedCandidate(
        provider="openalex", provider_record_id="W765", rank=1,
        identifiers={"openalex": "W765", "doi": "10.1000/shared"},
        title="Faster DOI-only OpenAlex record")])
    stage = _stage(db, openalex, europe)
    _save_plan(stage, ["openalex", "europepmc"])

    run = stage.start_run(stream="s1", background=False)

    assert run["status"] == "completed"
    assert [row["pmid"] for row in db.list()] == ["76543210"]
    paper = db.get("76543210", enrich=True)
    assert paper["identifiers"]["openalex"] == ["W765"]
    assert run["counts"]["collapsed_duplicates"] == 1


def test_provider_failure_is_partial_not_zero_results(tmp_path):
    db = _db(tmp_path)
    pubmed = FakeProvider("pubmed", [NormalizedCandidate(
        provider="pubmed", provider_record_id="111", rank=1,
        identifiers={"pmid": "111"}, title="Successful paper")])
    europe = FakeProvider(
        "europepmc", failure=ProviderTransportError(
            "europepmc", "fixture offline", retryable=True))
    stage = _stage(db, pubmed, europe)
    _save_plan(stage, ["pubmed", "europepmc"])

    run = stage.start_run(stream="s1", background=False)

    assert run["status"] == "partial"
    assert run["counts"]["raw_hits"] == 1
    assert run["counts"]["unique_papers"] == 1
    providers = {item["provider"]: item for item in run["providers"]}
    assert providers["pubmed"]["status"] == "completed"
    assert providers["europepmc"]["status"] == "failed"
    assert "transport_error" in providers["europepmc"]["error"]


def test_provider_usage_metadata_is_saved_without_raw_secrets(tmp_path):
    db = _db(tmp_path)
    rate = RateLimit(
        limit=100000, remaining=99998, reset="tomorrow",
        headers={"x-api-budget-usage": "2"})
    provider = FakeProvider("openalex", [], request_count=2, rate_limit=rate)
    stage = _stage(db, provider)
    _save_plan(stage, ["openalex"])

    run = stage.start_run(stream="s1", background=False)

    provider_run = run["providers"][0]
    assert provider_run["request_count"] == 2
    assert provider_run["rate_limit"]["remaining"] == 99998
    assert provider_run["rate_limit"]["headers"]["x-api-budget-usage"] == "2"
    csv_text = stage.export_run_csv(run["run_id"])
    assert "x-api-budget-usage" in csv_text


def test_mismatched_provider_payload_fails_without_phantom_run(tmp_path):
    db = _db(tmp_path)
    provider = FakeProvider("pubmed", [NormalizedCandidate(
        provider="openalex", provider_record_id="W999", rank=1,
        identifiers={"openalex": "W999"}, title="Miswired record")])
    stage = _stage(db, provider)
    _save_plan(stage, ["pubmed"])

    run = stage.start_run(stream="s1", background=False)

    assert run["status"] == "failed"
    assert run["counts"]["raw_hits"] == 0
    assert [(row["provider"], row["status"])
            for row in run["providers"]] == [("pubmed", "failed")]
    assert "invalid_response" in run["providers"][0]["error"]
    assert db.list() == []


def test_identifier_poor_title_match_waits_for_human_different_decision(tmp_path):
    db = _db(tmp_path)
    db.upsert_paper(Paper(
        pmid="22222222", title="A precise title shared by two provider records",
        authors="Kim A", year=2022))
    provider = FakeProvider("europepmc", [NormalizedCandidate(
        provider="europepmc", provider_record_id="AGR:XYZ", rank=1,
        identifiers={"europepmc": "AGR:XYZ"},
        title="A precise title shared by two provider records",
        authors=("Kim A",), year=2022)])
    stage = _stage(db, provider)
    _save_plan(stage, ["europepmc"])

    run = stage.start_run(stream="s1", background=False)

    assert db.stats()["total"] == 1
    assert run["counts"]["pending_review"] == 1
    assert run["counts"]["unique_papers"] == 0
    candidate = stage.dedup_candidates()[0]
    resolved = stage.resolve_dedup(candidate["id"], "different",
                                   decided_by="fixture reviewer")
    retried = stage.resolve_dedup(candidate["id"], "different",
                                  decided_by="fixture retry")
    assert resolved["status"] == "different"
    assert retried["resolved_paper_id"] == resolved["resolved_paper_id"]
    assert resolved["resolved_paper_id"].startswith("evd_")
    assert db.stats()["total"] == 2
    created = db.get(resolved["resolved_paper_id"], enrich=True)
    assert created["identifiers"]["europepmc"] == ["AGR:XYZ"]
    assert db.queries_for(resolved["resolved_paper_id"]) == [
        "europepmc native query"]
    refreshed = stage.get_run(run["run_id"])
    assert refreshed["counts"]["pending_review"] == 0
    assert refreshed["counts"]["unique_papers"] == 1


def test_multi_match_different_decision_creates_one_paper_for_group(tmp_path):
    db = _db(tmp_path)
    for pmid in ("22222221", "22222222"):
        db.upsert_paper(Paper(
            pmid=pmid, title="A shared long title with many matching tokens",
            authors="Kim A", year=2022))
    provider = FakeProvider("europepmc", [NormalizedCandidate(
        provider="europepmc", provider_record_id="AGR:MULTI", rank=1,
        identifiers={"europepmc": "AGR:MULTI"},
        title="A shared long title with many matching tokens",
        authors=("Kim A",), year=2022)])
    stage = _stage(db, provider)
    _save_plan(stage, ["europepmc"])
    run = stage.start_run(stream="s1", background=False)
    candidates = stage.dedup_candidates()
    assert len(candidates) == 2
    # One incoming record can be compared with several Library records. The
    # run ledger counts records awaiting review, not candidate pairs.
    assert run["counts"]["pending_review"] == 1

    first = stage.resolve_dedup(candidates[0]["id"], "different")
    second = stage.resolve_dedup(candidates[1]["id"], "different")

    assert first["resolved_paper_id"] == second["resolved_paper_id"]
    assert len(db.list(scope="all")) == 3
    group = db.list_dedup_candidates(status=None)
    assert {item["status"] for item in group} == {"different"}
    assert {item["resolved_paper_id"] for item in group} == {
        first["resolved_paper_id"]}
    refreshed = stage.get_run(run["run_id"])
    assert refreshed["counts"]["pending_review"] == 0
    assert refreshed["counts"]["unique_papers"] == 1


def test_multi_match_same_decision_closes_siblings_without_merge(tmp_path):
    db = _db(tmp_path)
    for pmid in ("33333331", "33333332"):
        db.upsert_paper(Paper(
            pmid=pmid, title="Another shared title with enough exact tokens",
            authors="Lee B", year=2023))
    provider = FakeProvider("europepmc", [NormalizedCandidate(
        provider="europepmc", provider_record_id="AGR:SAME", rank=1,
        identifiers={"europepmc": "AGR:SAME"},
        title="Another shared title with enough exact tokens",
        authors=("Lee B",), year=2023)])
    stage = _stage(db, provider)
    _save_plan(stage, ["europepmc"])
    run = stage.start_run(stream="s1", background=False)
    candidates = stage.dedup_candidates()
    chosen = candidates[0]

    resolved = stage.resolve_dedup(chosen["id"], "same")

    assert resolved["resolved_paper_id"] == chosen["existing_paper_id"]
    assert len(db.list(scope="all")) == 2
    group = db.list_dedup_candidates(status=None)
    assert sorted(item["status"] for item in group) == ["different", "same"]
    assert {item["resolved_paper_id"] for item in group} == {
        chosen["existing_paper_id"]}
    refreshed = stage.get_run(run["run_id"])
    assert refreshed["counts"]["pending_review"] == 0
    assert refreshed["counts"]["existing"] == 1


def test_repeated_pending_record_keeps_every_run_hit_until_review(tmp_path):
    db = _db(tmp_path)
    db.upsert_paper(Paper(
        pmid="44444444",
        title="A stable exact title for repeat duplicate review",
        authors="Kim A",
        year=2022,
    ))
    provider = FakeProvider("europepmc", [NormalizedCandidate(
        provider="europepmc",
        provider_record_id="AGR:REPEAT",
        rank=1,
        identifiers={"europepmc": "AGR:REPEAT"},
        title="A stable exact title for repeat duplicate review",
        authors=("Kim A",),
        year=2022,
    )])
    stage = _stage(db, provider)
    _save_plan(stage, ["europepmc"])

    first_run = stage.start_run(stream="s1", background=False)
    # Provider metadata can drift while its native record identity remains the
    # same. It must stay in the same review group.
    provider.candidates = [NormalizedCandidate(
        provider="europepmc",
        provider_record_id="AGR:REPEAT",
        rank=2,
        identifiers={"europepmc": "AGR:REPEAT"},
        title="A stable exact title for repeat duplicate review",
        authors=("Kim A Updated",),
        year=2023,
    )]
    second_run = stage.start_run(stream="s1", background=False)

    assert first_run["counts"]["pending_review"] == 1
    assert second_run["counts"]["pending_review"] == 1
    first_export = stage.export_run(first_run["run_id"])
    second_export = stage.export_run(second_run["run_id"])
    assert len(first_export["dedup_decisions"]) == 1
    assert len(second_export["dedup_decisions"]) == 1
    first_hit_id = first_export["run"]["hits"][0]["id"]
    second_hit_id = second_export["run"]["hits"][0]["id"]
    assert first_export["dedup_decisions"][0]["search_hit_ids"] == [first_hit_id]
    assert second_export["dedup_decisions"][0]["search_hit_ids"] == [second_hit_id]
    assert second_export["dedup_decisions"][0]["search_hit_id"] == second_hit_id
    assert second_export["dedup_decisions"][0]["legacy_search_hit_id"] == first_hit_id
    candidates = stage.dedup_candidates()
    assert len(candidates) == 1
    with db.conn() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM dedup_candidate_hits"
        ).fetchone()[0] == 2

    resolved = stage.resolve_dedup(candidates[0]["id"], "different")
    paper_id = resolved["resolved_paper_id"]
    assert paper_id.startswith("evd_")
    for run_id in (first_run["run_id"], second_run["run_id"]):
        refreshed = stage.get_run(run_id, include_hits=True)
        assert refreshed["counts"]["pending_review"] == 0
        assert refreshed["counts"]["unique_papers"] == 1
        assert refreshed["hits"][0]["paper_id"] == paper_id
        assert refreshed["hits"][0]["dedup_status"] == "review_different"


def test_repeated_identifier_conflict_is_counted_in_every_run(tmp_path):
    db = _db(tmp_path)
    db.upsert_paper(Paper(pmid="55555551", doi="10.5000/first"))
    db.upsert_paper(Paper(pmid="55555552", doi="10.5000/second"))
    provider = FakeProvider("europepmc", [NormalizedCandidate(
        provider="europepmc",
        provider_record_id="MED:CONFLICT",
        rank=1,
        identifiers={
            "pmid": "55555551",
            "doi": "10.5000/second",
            "europepmc": "MED:CONFLICT",
        },
        title="Conflicting exact identifiers",
    )])
    stage = _stage(db, provider)
    _save_plan(stage, ["europepmc"])

    first = stage.start_run(stream="s1", background=False)
    second = stage.start_run(stream="s1", background=False)

    assert first["counts"]["conflicts"] == 1
    assert second["counts"]["conflicts"] == 1
    assert len(stage.export_run(first["run_id"])["dedup_decisions"]) == 2
    assert len(stage.export_run(second["run_id"])["dedup_decisions"]) == 2
    assert len(stage.dedup_candidates(status="conflict")) == 2
    with db.conn() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM dedup_candidate_hits"
        ).fetchone()[0] == 4


def test_same_review_keeps_new_and_existing_counts_mutually_exclusive(tmp_path):
    db = _db(tmp_path)
    pubmed = FakeProvider("pubmed", [NormalizedCandidate(
        provider="pubmed",
        provider_record_id="56666666",
        rank=1,
        identifiers={"pmid": "56666666"},
        title="One paper found through an exact and an id poor record",
        authors=("Lee B",),
        year=2024,
    )])
    europe = FakeProvider("europepmc", [NormalizedCandidate(
        provider="europepmc",
        provider_record_id="AGR:SAME-RUN",
        rank=2,
        identifiers={"europepmc": "AGR:SAME-RUN"},
        title="One paper found through an exact and an id poor record",
        authors=("Lee B",),
        year=2024,
    )])
    stage = _stage(db, pubmed, europe)
    _save_plan(stage, ["pubmed", "europepmc"])

    run = stage.start_run(stream="s1", background=False)
    assert run["counts"]["new"] == 1
    assert run["counts"]["existing"] == 0
    assert run["counts"]["pending_review"] == 1

    stage.resolve_dedup(stage.dedup_candidates()[0]["id"], "same")
    refreshed = stage.get_run(run["run_id"])
    assert refreshed["counts"]["unique_papers"] == 1
    assert refreshed["counts"]["collapsed_duplicates"] == 1
    assert refreshed["counts"]["new"] == 1
    assert refreshed["counts"]["existing"] == 0


def test_existing_local_metadata_wins_and_provider_fills_blanks(tmp_path):
    db = _db(tmp_path)
    db.upsert_paper(Paper(pmid="33333333", title="Locally confirmed title",
                          doi="10.3000/local", raw={}))
    pubmed = FakeProvider("pubmed", [NormalizedCandidate(
        provider="pubmed", provider_record_id="33333333", rank=1,
        identifiers={"pmid": "33333333", "doi": "10.3000/local"},
        title="Provider title must not overwrite local",
        journal="Provider fills this blank")])
    stage = _stage(db, pubmed)
    _save_plan(stage, ["pubmed"])

    run = stage.start_run(stream="s1", background=False)

    paper = db.get("33333333")
    assert paper["title"] == "Locally confirmed title"
    assert paper["journal"] == "Provider fills this blank"
    assert run["counts"]["new"] == 0
    assert run["counts"]["existing"] == 1


def test_legacy_facade_reports_archived_exact_matches_separately(tmp_path):
    db = _db(tmp_path)
    db.upsert_paper(Paper(pmid="44444444", title="Archived paper"))
    db.set_archived(["44444444"], True)
    pubmed = FakeProvider("pubmed", [NormalizedCandidate(
        provider="pubmed", provider_record_id="44444444", rank=1,
        identifiers={"pmid": "44444444"}, title="Archived paper")])
    stage = _stage(db, pubmed)

    result = stage.run(query="legacy native query", engine="pubmed")

    assert result["archived_matches"] == 1
    assert result["existing"] == 0
    assert result["added"] == 0


def test_crossref_only_schedules_new_or_incomplete_records_once(tmp_path):
    db = _db(tmp_path)

    class CountingCrossref:
        def __init__(self):
            self.calls = 0

        def enrich(self, doi):
            self.calls += 1
            return EnrichmentResult(
                provider="crossref", doi=doi, status="ok",
                fields={"journal": "Filled by Crossref"})

    crossref = CountingCrossref()
    stage = SearchStage(db, crossref_factory=lambda: crossref)
    settings.save({"search_provider_enabled": {"crossref": True}})
    db.upsert_paper(Paper(
        pmid="55555555", title="Complete", authors="Han JP",
        journal="Journal", year=2026, doi="10.5555/complete",
        abstract="Complete abstract"))
    db.upsert_paper(Paper(
        pmid="66666666", title="Incomplete", doi="10.5555/incomplete"))

    stage._schedule_enrichment(
        "55555555", "10.5555/complete", is_new=False)
    assert crossref.calls == 0

    stage._schedule_enrichment(
        "66666666", "10.5555/incomplete", is_new=False)
    deadline = time.monotonic() + 1
    while (not db.list_enrichment_snapshots(
            "66666666", provider="crossref")
           and time.monotonic() < deadline):
        time.sleep(0.005)
    assert crossref.calls == 1
    assert db.get("66666666")["journal"] == "Filled by Crossref"
    assert len(db.list_enrichment_snapshots(
        "66666666", provider="crossref")) == 1

    # A second overlapping provider hit must not spend another API call.
    stage._schedule_enrichment(
        "66666666", "10.5555/incomplete", is_new=True)
    time.sleep(0.02)
    assert crossref.calls == 1
