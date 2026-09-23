"""The core invariant: a fresh search refreshes metadata but must NEVER
clobber curation (triage / pdf / curated stream)."""
from evidica.db import Database
from evidica.models import Paper, PdfStatus

def _db(tmp_path):
    db = Database(path=str(tmp_path / "t.db"))
    db.init()
    return db

def test_upsert_preserves_curation(tmp_path):
    db = _db(tmp_path)
    db.upsert_paper(Paper(pmid="123", title="Old title", stream="s1"))
    db.update("123", triage_tag="core", pdf_status=PdfStatus.DOWNLOADED.value,
              pdf_path="/x/123.pdf", pdf_source="unpaywall", stream="s2")
    # re-run search: same PMID comes back with refreshed metadata + a different stream
    db.upsert_paper(Paper(pmid="123", title="New title", stream="s9"))
    row = db.get("123")
    assert row["title"] == "New title"            # metadata refreshed
    assert row["triage_tag"] == "core"            # curation preserved
    assert row["pdf_status"] == "downloaded"      # preserved
    assert row["pdf_path"] == "/x/123.pdf"        # preserved
    assert row["stream"] == "s2"                  # curated stream kept (COALESCE)

def test_list_filters(tmp_path):
    db = _db(tmp_path)
    db.upsert_paper(Paper(pmid="1", title="Alpha valve", stream="s1", year=2020))
    db.upsert_paper(Paper(pmid="2", title="Beta repair", stream="s2", year=2021))
    db.update("1", triage_tag="core")
    assert {r["pmid"] for r in db.list(stream="s1")} == {"1"}
    assert {r["pmid"] for r in db.list(triage="core")} == {"1"}
    assert {r["pmid"] for r in db.list(search="beta")} == {"2"}   # case-insensitive LIKE
    assert len(db.list()) == 2

def test_stats(tmp_path):
    db = _db(tmp_path)
    db.upsert_paper(Paper(pmid="1", stream="s1"))
    db.update("1", triage_tag="core")
    s = db.stats()
    assert s["total"] == 1
    assert s["by_triage"]["core"] == 1

def test_update_rejects_unknown_field(tmp_path):
    db = _db(tmp_path)
    db.upsert_paper(Paper(pmid="1"))
    try:
        db.update("1", made_up_column="x")
    except ValueError:
        return
    raise AssertionError("expected ValueError for unknown field")
