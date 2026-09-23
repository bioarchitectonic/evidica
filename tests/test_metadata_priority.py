from evidica.db import Database
from evidica.models import Paper
from evidica.search.types import NormalizedCandidate


def _db(tmp_path):
    db = Database(tmp_path / "evidica.db")
    db.init()
    return db


def _candidate(provider, *, title="", abstract="", identifiers=None):
    return NormalizedCandidate(
        provider=provider,
        provider_record_id=f"{provider}:1",
        rank=1,
        identifiers=identifiers or {},
        title=title,
        authors=("Han J", "Kim A"),
        abstract=abstract,
    )


def test_candidate_metadata_priority_is_independent_of_completion_order(tmp_path):
    db = _db(tmp_path)
    db.upsert_paper(
        Paper(
            pmid="1",
            title="OpenAlex initial",
            raw={"source": "openalex"},
        )
    )
    pubmed = _candidate(
        "pubmed",
        title="PubMed preferred",
        abstract="Non-empty abstract",
        identifiers={"doi": "10.1000/X"},
    )
    openalex = _candidate(
        "openalex",
        title="OpenAlex finished last",
        abstract="",
        identifiers={"openalex": "W1"},
    )

    updated = db.upsert_candidate_metadata("1", pubmed)
    late = db.upsert_candidate_metadata("1", openalex)

    row = db.get("1", enrich=True)
    assert row["title"] == "PubMed preferred"
    assert row["abstract"] == "Non-empty abstract"
    assert row["identifiers"]["doi"] == ["10.1000/x"]
    assert row["identifiers"]["openalex"] == ["W1"]
    assert "title" in updated["updated_fields"]
    assert "title" in late["preserved_fields"]
    assert db.metadata_sources_for("1")["title"]["source"] == "pubmed"


def test_local_verified_value_is_protected_and_crossref_only_fills_gaps(tmp_path):
    db = _db(tmp_path)
    db.upsert_paper(Paper(pmid="1", title="Verified locally", journal=""))
    db.mark_metadata_source("1", ["title"], source="local")

    db.upsert_candidate_metadata(
        "1",
        {
            "provider": "crossref",
            "title": "Crossref replacement",
            "journal": "Filled Journal",
            "identifiers": {"doi": "10.1000/x"},
        },
    )

    row = db.get("1")
    assert row["title"] == "Verified locally"
    assert row["journal"] == "Filled Journal"
    sources = db.metadata_sources_for("1")
    assert sources["title"]["source"] == "local"
    assert sources["journal"]["source"] == "crossref"
