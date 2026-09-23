"""Coverage Beta route contracts, isolated from all live scholarly APIs."""
from __future__ import annotations

import csv
import io
import time

import pytest
from fastapi.testclient import TestClient

from evidica import settings
from evidica.db import Database
from evidica.models import Paper
from evidica.pipeline import Pipeline
from evidica.search import (
    CandidateBatch,
    NormalizedCandidate,
    ProviderCapabilities,
    ProviderReadiness,
    ProviderRegistry,
    ProviderTransportError,
    SearchProvider,
)
import evidica.web.app as appmod


class FakeProvider(SearchProvider):
    api_version = "fixture-v1"
    capabilities = ProviderCapabilities(reports_total=True)

    def __init__(self, provider_id, candidates=(), *, failure=None):
        self.provider_id = provider_id
        self.display_name = provider_id.title()
        self.candidates = list(candidates)
        self.failure = failure

    def readiness(self):
        return ProviderReadiness(configured=True, ready=True, detail="fixture")

    def search(self, query, *, limit=100):
        query = self.validate_query(query)
        limit = self.validate_limit(limit)
        if self.failure:
            raise self.failure
        values = self.candidates[:limit]
        return CandidateBatch(
            provider=self.provider_id,
            query=query,
            candidates=values,
            total=len(values),
            api_version=self.api_version,
        )


@pytest.fixture
def coverage_api(tmp_path, monkeypatch):
    """Swap the app's pipeline and settings file for per-test fixtures."""
    monkeypatch.setattr(settings, "SETTINGS_PATH", tmp_path / "settings.json")
    settings.save({
        "search_provider_enabled": {
            "pubmed": True,
            "openalex": True,
            "europepmc": True,
            "crossref": False,
        }
    })

    pubmed = FakeProvider("pubmed", [NormalizedCandidate(
        provider="pubmed",
        provider_record_id="11223344",
        rank=1,
        identifiers={"pmid": "11223344", "doi": "10.5555/coverage"},
        title="Successful coverage result",
        authors=("Han JP",),
        year=2026,
    )])
    openalex = FakeProvider("openalex")
    europepmc = FakeProvider(
        "europepmc",
        failure=ProviderTransportError(
            "europepmc", "fixture transport unavailable", retryable=True),
    )
    registry = ProviderRegistry((pubmed, openalex, europepmc))

    db = Database(path=str(tmp_path / "coverage-api.db"))
    db.init()
    isolated = Pipeline(db)
    isolated.search._registry_factory = lambda: registry
    monkeypatch.setattr(appmod, "pipe", isolated)
    return TestClient(appmod.app), isolated


def _wait_for_run(client, run_id, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/search/runs/{run_id}")
        assert response.status_code == 200
        run = response.json()
        if run["status"] in {"completed", "partial", "failed", "interrupted"}:
            return run
        time.sleep(0.01)
    pytest.fail(f"search run {run_id} did not reach a terminal state")


def test_coverage_routes_preserve_partial_failure_and_export_audit(coverage_api):
    client, _ = coverage_api

    providers = client.get("/api/search/providers")
    assert providers.status_code == 200
    descriptors = {item["id"]: item for item in providers.json()["providers"]}
    assert {"pubmed", "openalex", "europepmc", "crossref"} <= set(descriptors)
    assert descriptors["pubmed"]["credential_ready"] is True
    assert descriptors["crossref"]["role"] == "enrichment"
    assert descriptors["pubmed"]["health"] == "not_checked"

    checked = client.post("/api/search/providers/pubmed/check")
    assert checked.status_code == 200
    checked_provider = checked.json()["provider"]
    assert checked_provider["health"] == "available"
    assert checked_provider["last_check_status"] == "ok"
    assert checked_provider["last_check"]
    assert checked_provider["last_check_error"] is None

    unknown_check = client.post("/api/search/providers/scopus/check")
    assert unknown_check.status_code == 400
    assert unknown_check.json()["code"] == "unknown_provider"

    saved = client.put("/api/search/plan", json={
        "stream": "coverage",
        "name": "Coverage fixture",
        "plans": [
            {"provider": "pubmed", "query": "pubmed native", "limit": 20},
            {"provider": "europepmc", "query": "europe pmc native", "limit": 20},
        ],
    })
    assert saved.status_code == 200
    plan = saved.json()
    assert plan["plan_id"]
    assert {item["provider"] for item in plan["plans"]} == {"pubmed", "europepmc"}

    loaded = client.get("/api/search/plan", params={"stream": "coverage"})
    assert loaded.status_code == 200
    assert loaded.json()["plan_id"] == plan["plan_id"]
    loaded_queries = {item["provider"]: item["query"]
                      for item in loaded.json()["plans"]}
    assert loaded_queries["europepmc"] == "europe pmc native"

    started = client.post("/api/search/runs", json={"stream": "coverage"})
    assert started.status_code == 202
    run_id = started.json()["run_id"]
    run = _wait_for_run(client, run_id)

    # A failed provider is explicit. It must not masquerade as a successful
    # zero-result response or discard records from a provider that succeeded.
    assert run["status"] == "partial"
    assert run["counts"]["raw_hits"] == 1
    assert run["counts"]["unique_papers"] == 1
    provider_runs = {item["provider"]: item for item in run["providers"]}
    assert provider_runs["pubmed"]["status"] == "completed"
    assert provider_runs["pubmed"]["raw_hits"] == 1
    assert provider_runs["europepmc"]["status"] == "failed"
    assert provider_runs["europepmc"]["raw_hits"] == 0
    assert "transport_error" in provider_runs["europepmc"]["error"]

    history = client.get("/api/search/runs", params={"stream": "coverage"})
    assert history.status_code == 200
    assert [item["run_id"] for item in history.json()["runs"]] == [run_id]

    audit_json = client.get(f"/api/search/runs/{run_id}/export")
    assert audit_json.status_code == 200
    assert audit_json.json()["run"]["id"] == run_id
    assert len(audit_json.json()["run"]["hits"]) == 1

    audit_csv = client.get(
        f"/api/search/runs/{run_id}/export", params={"format": "csv"})
    assert audit_csv.status_code == 200
    rows = list(csv.DictReader(io.StringIO(audit_csv.text)))
    assert {row["provider"] for row in rows} == {"pubmed", "europepmc"}
    assert next(row for row in rows if row["provider"] == "europepmc")["status"] == "failed"


def test_legacy_search_rejects_unknown_engine_instead_of_falling_back(coverage_api):
    client, _ = coverage_api
    response = client.post("/api/search", json={
        "query": "should never be sent",
        "engine": "not-a-provider",
        "retmax": 10,
    })
    assert response.status_code == 400
    assert response.json()["code"] == "unknown_provider"


def test_search_history_is_pageable_without_hiding_older_runs(coverage_api):
    client, isolated = coverage_api
    run_ids = []
    for index in range(25):
        run_id = f"sr_page_{index:02d}"
        isolated.db.create_search_run(run_id=run_id, stream="pagination")
        run_ids.append(run_id)

    first = client.get(
        "/api/search/runs",
        params={"stream": "pagination", "limit": 20, "offset": 0},
    )
    second = client.get(
        "/api/search/runs",
        params={"stream": "pagination", "limit": 20, "offset": 20},
    )
    assert first.status_code == 200 and second.status_code == 200
    first_payload, second_payload = first.json(), second.json()
    assert first_payload["limit"] == 20
    assert first_payload["offset"] == 0
    assert first_payload["has_more"] is True
    assert second_payload["offset"] == 20
    assert second_payload["has_more"] is False
    first_ids = {row["run_id"] for row in first_payload["runs"]}
    second_ids = {row["run_id"] for row in second_payload["runs"]}
    assert len(first_ids) == 20
    assert len(second_ids) == 5
    assert not first_ids & second_ids
    assert first_ids | second_ids == set(run_ids)


def test_settings_api_is_write_only_for_provider_secrets(coverage_api):
    client, _ = coverage_api
    ncbi_secret = "ncbi-secret-must-never-return"
    openalex_secret = "openalex-secret-must-never-return"

    written = client.post("/api/settings", json={
        "ncbi_api_key": ncbi_secret,
        "openalex_api_key": openalex_secret,
    })
    assert written.status_code == 200
    assert written.json()["ncbi_api_key_configured"] is True
    assert written.json()["openalex_api_key_configured"] is True

    fetched = client.get("/api/settings")
    assert fetched.status_code == 200
    payload = fetched.json()
    assert "ncbi_api_key" not in payload
    assert "openalex_api_key" not in payload
    assert ncbi_secret not in fetched.text
    assert openalex_secret not in fetched.text
    # The write did persist; only the public API representation is redacted.
    assert settings.effective()["ncbi_api_key"] == ncbi_secret
    assert settings.effective()["openalex_api_key"] == openalex_secret


def test_quick_export_source_filter_uses_canonical_provenance(coverage_api):
    client, isolated = coverage_api
    isolated.db.upsert_paper(Paper(
        pmid="evd_openalex_fixture",
        title="OpenAlex only",
        raw={"source": "openalex"},
    ))
    isolated.db.register_identifier(
        "evd_openalex_fixture", "openalex", "W123", provider="openalex")
    isolated.db.upsert_paper(Paper(
        pmid="99887766",
        title="PubMed only",
        raw={"source": "pubmed"},
    ))
    isolated.db.register_identifier(
        "99887766", "pmid", "99887766", provider="pubmed")

    response = client.get("/api/export.csv", params={"source": "openalex"})
    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert [row["paper_id"] for row in rows] == ["evd_openalex_fixture"]
    assert rows[0]["openalex_id"] == "W123"
    assert rows[0]["sources"] == "openalex"
