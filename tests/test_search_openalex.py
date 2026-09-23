"""OpenAlex search engine (evidica/stages/search.py) — fixture-based, no network.

Covers the parts that can break offline: rebuilding the abstract from OpenAlex's
inverted index, PMID-vs-OpenAlex keying, field mapping, and the shared
provenance/upsert path that both engines run through.
"""
from evidica.pipeline import Pipeline
from evidica.stages.search import SearchStage
from evidica.models import Paper
from evidica.search import UnknownProviderError
import pytest


# a trimmed OpenAlex `works` record, shaped like the live API
WORK = {
    "id": "https://openalex.org/W2755950973",
    "ids": {"openalex": "https://openalex.org/W2755950973",
            "pmid": "https://pubmed.ncbi.nlm.nih.gov/29029897",
            "doi": "https://doi.org/10.1016/j.jacc.2017.09.001"},
    "title": "Tricuspid valve repair outcomes",
    "doi": "https://doi.org/10.1016/j.jacc.2017.09.001",
    "publication_year": 2017,
    "authorships": [{"author": {"display_name": "Wang TKM"}},
                    {"author": {"display_name": "Griffin BP"}}],
    "primary_location": {"source": {"display_name": "J Am Coll Cardiol"}},
    "abstract_inverted_index": {"Repair": [0], "improved": [1], "survival": [2]},
}


def test_abstract_from_inverted_index():
    assert SearchStage._abstract_from_inverted(
        {"We": [0], "used": [1], "REML": [2]}) == "We used REML"
    assert SearchStage._abstract_from_inverted(None) == ""
    assert SearchStage._abstract_from_inverted({}) == ""


def test_inverted_index_respects_positions():
    inv = {"beta": [3], "alpha": [0], "gamma": [1, 4], "delta": [2]}
    assert SearchStage._abstract_from_inverted(inv) == "alpha gamma delta beta gamma"


def test_pmid_extraction():
    assert SearchStage._pmid_from_ids(
        {"pmid": "https://pubmed.ncbi.nlm.nih.gov/29029897"}) == "29029897"
    assert SearchStage._pmid_from_ids({"doi": "10.1/x"}) is None
    assert SearchStage._pmid_from_ids(None) is None


def test_openalex_paper_keyed_by_pmid_when_present():
    p = SearchStage._openalex_paper(WORK, "s1")
    assert p.pmid == "29029897"                     # real PMID -> de-dupes with PubMed
    assert p.doi == "10.1016/j.jacc.2017.09.001"    # bare DOI, like the PubMed path
    assert p.journal == "J Am Coll Cardiol"
    assert p.authors == "Wang TKM, Griffin BP"
    assert p.year == 2017
    assert p.abstract == "Repair improved survival"
    assert p.stream == "s1"
    assert p.raw == {"source": "openalex", "openalex_id": "W2755950973"}


def test_openalex_paper_falls_back_to_openalex_id():
    w = {**WORK, "ids": {"openalex": "https://openalex.org/W2755950973"}}
    p = SearchStage._openalex_paper(w, None)
    assert p.pmid == "W2755950973"                  # no PMID -> keyed by OpenAlex id


def test_openalex_paper_skips_record_with_no_id():
    w = {**WORK, "id": "", "ids": {}}
    assert SearchStage._openalex_paper(w, None) is None


def test_openalex_paper_survives_missing_fields():
    p = SearchStage._openalex_paper({"id": "https://openalex.org/W1"}, None)
    assert p.pmid == "W1"
    assert p.title == "" and p.authors == "" and p.journal == "" and p.abstract == ""
    assert p.doi is None and p.year is None


def test_run_records_engine_and_provenance(monkeypatch):
    """The engine-agnostic run() path: it stamps source + query provenance and
    upserts, whichever engine produced the papers (patched here, no network)."""
    pipe = Pipeline()
    with pipe.db.conn() as c:
        c.execute("DELETE FROM papers")
    monkeypatch.setattr(pipe.search, "_fetch",
                        lambda *a, **k: [Paper(pmid="W99", title="X")])
    res = pipe.search.run(query="tricuspid", engine="openalex")
    assert res["engine"] == "openalex" and res["found"] == 1
    row = pipe.db.get("W99")
    import json
    raw = json.loads(row["raw"])
    assert raw["source"] == "openalex"
    assert raw["queries"] == ["tricuspid"]


def test_run_defaults_to_pubmed(monkeypatch):
    pipe = Pipeline()
    calls = []

    def fake_fetch(engine, query, stream, retmax):
        calls.append(engine)
        return []

    monkeypatch.setattr(pipe.search, "_fetch", fake_fetch)
    res = pipe.search.run(query="q")               # no engine arg
    assert res["engine"] == "pubmed"
    assert calls == ["pubmed"]


def test_run_rejects_unknown_engine(monkeypatch):
    pipe = Pipeline()
    calls = []
    monkeypatch.setattr(pipe.search, "_fetch",
                        lambda engine, *a, **k: (calls.append(engine), [])[1])
    with pytest.raises(UnknownProviderError):
        pipe.search.run(query="q", engine="scopus")
    assert calls == []
