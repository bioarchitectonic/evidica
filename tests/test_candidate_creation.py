from evidica.db import Database
from evidica.search.types import NormalizedCandidate


def _db(tmp_path):
    db = Database(tmp_path / "evidica.db")
    db.init()
    return db


def test_candidate_with_pmid_keeps_legacy_compatible_local_key(tmp_path):
    db = _db(tmp_path)
    candidate = NormalizedCandidate(
        provider="pubmed",
        provider_record_id="12345",
        rank=1,
        identifiers={"pmid": "12345", "doi": "10.1000/X"},
        title="Candidate title",
        authors=("Han J", "Kim A"),
    )

    paper_id = db.create_paper_from_candidate(candidate)

    assert paper_id == "12345"
    row = db.get(paper_id, enrich=True)
    assert row["paper_id"] == "12345"
    assert row["external_pmid"] == "12345"
    assert row["authors"] == "Han J, Kim A"
    assert row["identifiers"]["doi"] == ["10.1000/x"]
    assert db.metadata_sources_for(paper_id)["title"]["source"] == "pubmed"


def test_candidate_without_pmid_gets_opaque_evd_key(tmp_path):
    db = _db(tmp_path)
    candidate = NormalizedCandidate(
        provider="europepmc",
        provider_record_id="AGR:1",
        rank=1,
        identifiers={"europepmc": "AGR:1"},
        title="No PMID",
    )

    paper_id = db.create_paper_from_candidate(candidate)

    assert paper_id.startswith("evd_")
    assert db.get(paper_id, enrich=True)["external_pmid"] is None
