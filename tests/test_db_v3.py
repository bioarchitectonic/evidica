"""Coverage-beta schema, identity, dedup, and provenance contracts."""
import json
import sqlite3

from evidica.db import Database
from evidica.identity import duplicate_reason, normalize_identifier
from evidica.models import Paper


def _db(tmp_path):
    db = Database(tmp_path / "evidica.db")
    db.init()
    return db


def test_v2_migration_is_additive_backed_up_and_preserves_manuscript_refs(tmp_path):
    path = tmp_path / "evidica.db"
    legacy = sqlite3.connect(path)
    legacy.executescript(
        """
        CREATE TABLE papers (
            pmid TEXT PRIMARY KEY,
            title TEXT, authors TEXT, journal TEXT, year INTEGER,
            doi TEXT, abstract TEXT, stream TEXT, triage_tag TEXT,
            pdf_status TEXT DEFAULT 'none', pdf_path TEXT, pdf_source TEXT,
            notes_status TEXT DEFAULT 'none', raw TEXT,
            created_at REAL, updated_at REAL, archived_at REAL
        );
        CREATE TABLE manuscript_sources (
            source_id TEXT PRIMARY KEY,
            linked_pmid TEXT
        );
        PRAGMA user_version=2;
        """
    )
    legacy.execute(
        "INSERT INTO papers (pmid,title,doi,raw) VALUES (?,?,?,?)",
        (
            "12345",
            "PMID paper",
            "https://doi.org/10.1000/ABC",
            json.dumps({"source": "pubmed"}),
        ),
    )
    legacy.execute(
        "INSERT INTO papers (pmid,title,raw) VALUES (?,?,?)",
        ("W99", "OpenAlex paper", json.dumps({"source": "openalex"})),
    )
    legacy.execute(
        "INSERT INTO manuscript_sources VALUES (?,?)", ("source-1", "12345")
    )
    legacy.commit()
    legacy.close()

    db = Database(path)
    db.init()

    with db.conn() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        assert conn.execute(
            "SELECT linked_pmid FROM manuscript_sources"
        ).fetchone()[0] == "12345"
        assert {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        } >= {
            "paper_identifiers",
            "search_plans",
            "search_plan_queries",
            "search_runs",
            "search_provider_runs",
            "search_hits",
            "dedup_candidates",
            "dedup_candidate_hits",
            "enrichment_snapshots",
        }

    assert db.resolve_identity({"pmid": "https://pubmed.ncbi.nlm.nih.gov/12345/"}).paper_id == "12345"
    assert db.resolve_identity({"doi": "DOI:10.1000/abc"}).paper_id == "12345"
    assert db.resolve_identity({"openalex": "https://openalex.org/W99"}).paper_id == "W99"
    assert len(list((tmp_path / "backups").glob("evidica_before_schema_v3_*.db"))) == 1
    db.init()
    assert len(list((tmp_path / "backups").glob("evidica_before_schema_v3_*.db"))) == 1


def test_exact_identifier_resolution_reports_disagreement(tmp_path):
    db = _db(tmp_path)
    db.upsert_paper(Paper(pmid="100", doi="10.1000/a"))
    db.upsert_paper(Paper(pmid="200", doi="10.1000/b"))
    resolution = db.resolve_identity(
        {"pmid": "100", "doi": "https://doi.org/10.1000/B"}
    )
    assert resolution.paper_id is None
    assert resolution.is_conflict
    assert resolution.conflicting_paper_ids == ("100", "200")

    result = db.register_identifier(
        "200", "provider_id", "opaque:CaseSensitive", provider="example"
    )
    assert result["conflict_paper_id"] is None
    assert db.resolve_identity(
        {"provider_id": "opaque:CaseSensitive"}, provider="example"
    ).paper_id == "200"


def test_enriched_rows_keep_legacy_key_and_expose_identity_provenance(tmp_path):
    db = _db(tmp_path)
    paper_id = db.create_paper_from_candidate(
        {
            "title": "A paper without PMID",
            "doi": "10.1000/no-pmid",
            "identifiers": {"openalex": "W123"},
        },
        provider="openalex",
    )
    assert paper_id.startswith("evd_")

    plan = db.save_search_plan(
        stream="s1",
        queries={
            "openalex": {"query": "valve", "result_limit": 20},
            "pubmed": {"query": "valve[tiab]", "enabled": True},
        },
    )
    run = db.create_search_run(plan_id=plan["id"])
    db.start_provider_run(run["id"], "openalex")
    db.record_search_hit(
        run["id"],
        "openalex",
        "W123",
        original_rank=1,
        paper_id=paper_id,
        dedup_status="exact",
        library_status="new",
    )

    row = db.get(paper_id, enrich=True)
    assert row["pmid"] == paper_id
    assert row["paper_id"] == paper_id
    assert row["external_pmid"] is None
    assert row["identifiers"]["doi"] == ["10.1000/no-pmid"]
    assert row["identifiers"]["openalex"] == ["W123"]
    assert row["sources"] == ["openalex"]
    assert row["search_run_ids"] == [run["id"]]
    assert db.provenance_for(paper_id) == {
        "sources": ["openalex"],
        "run_ids": [run["id"]],
    }


def test_duplicate_rules_only_suggest_and_remember_different_decision(tmp_path):
    db = _db(tmp_path)
    db.upsert_paper(
        Paper(
            pmid="1",
            title="Long term outcomes after minimally invasive valve repair",
            authors="Han JP, Kim A",
            year=2022,
        )
    )
    candidate = {
        "title": "Long-term outcomes after minimally invasive valve repair",
        "authors": "Han J",
        "year": 2023,
    }
    assert duplicate_reason(candidate, db.get("1")) == "title_exact"
    suggestions = db.suggest_duplicates(
        candidate, provider="europepmc", provider_record_id="MED:1"
    )
    assert len(suggestions) == 1
    assert suggestions[0]["status"] == "pending"

    decided = db.resolve_dedup_candidate(
        suggestions[0]["id"], "different", decided_by="tester"
    )
    assert decided["status"] == "different"
    again = db.suggest_duplicates(
        candidate, provider="europepmc", provider_record_id="MED:1"
    )
    assert len(again) == 1
    assert again[0]["status"] == "different"
    assert db.list_dedup_candidates(status="pending") == []

    # Exact identifiers use the resolver and never enter fuzzy review.
    assert db.suggest_duplicates(
        {**candidate, "identifiers": {"pmid": "1"}}
    ) == []


def test_run_ledger_partial_counts_export_and_restart_interruption(tmp_path):
    db = _db(tmp_path)
    db.upsert_paper(Paper(pmid="1", title="Shared paper"))
    run = db.create_search_run(
        provider_queries={
            "pubmed": {"query": "heart", "result_limit": 10},
            "openalex": {"query": "heart", "result_limit": 10},
        }
    )
    for provider, provider_id in (("pubmed", "1"), ("openalex", "W1")):
        db.start_provider_run(run["id"], provider, api_version="test")
        db.record_search_hit(
            run["id"],
            provider,
            provider_id,
            original_rank=1,
            paper_id="1",
            dedup_status="exact",
            library_status="existing",
        )
    db.finish_provider_run(run["id"], "pubmed", status="completed")
    db.finish_provider_run(
        run["id"], "openalex", status="failed", error="rate limited"
    )
    finished = db.finish_search_run(run["id"])
    assert finished["status"] == "partial"
    assert finished["raw_hits"] == 2
    assert finished["unique_papers"] == 1
    assert finished["collapsed_duplicates"] == 1
    assert finished["existing_papers"] == 1
    exported = db.export_search_run(run["id"])
    assert exported["schema_version"] == 3
    assert [p["provider"] for p in exported["run"]["providers"]] == [
        "openalex",
        "pubmed",
    ]

    interrupted = db.create_search_run(
        provider_queries={"europepmc": "query"}
    )
    db.start_provider_run(interrupted["id"], "europepmc")
    db.init()
    restarted = db.get_search_run(interrupted["id"])
    assert restarted["status"] == "interrupted"
    assert restarted["providers"][0]["status"] == "interrupted"
    assert "restarted" in restarted["error"].lower()


def test_enrichment_snapshots_are_append_only_and_decoded(tmp_path):
    db = _db(tmp_path)
    db.upsert_paper(Paper(pmid="123", doi="10.1000/x"))
    first = db.record_enrichment_snapshot(
        "123",
        "crossref",
        {"title": ["Crossref title"]},
        external_id="10.1000/x",
        applied_fields=["journal"],
        fetched_at=10,
    )
    second = db.record_enrichment_snapshot(
        "123",
        "crossref",
        {"license": [{"URL": "https://example.test"}]},
        external_id="10.1000/x",
        fetched_at=20,
    )
    assert first["payload"]["title"] == ["Crossref title"]
    assert first["applied_fields"] == ["journal"]
    assert [row["id"] for row in db.list_enrichment_snapshots("123")] == [
        second["id"],
        first["id"],
    ]


def test_identifier_normalizers_do_not_guess_invalid_values():
    assert normalize_identifier("pmid", "not-a-pmid") is None
    assert normalize_identifier("doi", "not-a-doi") is None
    assert normalize_identifier("pmcid", "PMC00042").value == "PMC42"
    assert normalize_identifier("openalex", "https://openalex.org/w0009").value == "W9"
