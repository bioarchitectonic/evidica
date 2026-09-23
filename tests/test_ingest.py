"""Import papers from scraped Obsidian notes (IngestStage). Throwaway DB + vault."""
import pytest

from evidica.db import Database
from evidica.models import Paper
from evidica.stages.ingest import IngestStage
from evidica import settings

SAMPLE = """# my_review

**Query:** `(something[tiab])`
**Total:** 3 papers

---

## [1] First paper on cone repair. #core #s2
- **Authors:** Wang TKM, Griffin BP, et al.
- **Journal:** Open heart (2020)
- **PMID:** [32206317](https://pubmed.ncbi.nlm.nih.gov/32206317/)
- **DOI:** [10.1136/openhrt-2019-001227](https://doi.org/10.1136/openhrt-2019-001227)
- **Type:** Journal Article, Meta-Analysis

**Abstract:**

Tricuspid valve disease is increasingly encountered; this is the abstract body.

---

## [2] Second paper, no DOI line. #maybe #s3a
- **Authors:** Kim J, Lee S
- **Journal:** Cardiology clinics (2019)
- **PMID:** [18023660](https://pubmed.ncbi.nlm.nih.gov/18023660/)
- **Type:** Journal Article

**Abstract:**

Second abstract text here.

---

## [3] An index heading with no PMID at all.
- a note line without any identifier

---
"""


@pytest.fixture(autouse=True)
def _clean():
    settings.save({"search_streams": []})        # start with no streams configured
    yield
    settings.save({"search_streams": []})


def _db(tmp_path):
    db = Database(path=str(tmp_path / "t.db"))
    db.init()
    return db


def _vault(tmp_path, text=SAMPLE):
    v = tmp_path / "vault"
    v.mkdir()
    (v / "note.md").write_text(text, encoding="utf-8")
    return v


def test_import_counts_and_streams(tmp_path):
    db = _db(tmp_path)
    r = IngestStage(db).run(vault=str(_vault(tmp_path)))
    assert r["imported"] == 2
    assert r["updated"] == 0
    assert r["skipped_no_pmid"] == 1            # the [3] index heading, not the title
    assert r["streams_added"] == ["s2", "s3a"]
    assert set(settings.stream_ids()) == {"s2", "s3a"}   # auto-registered
    assert db.stats()["total"] == 2


def test_import_extracts_full_metadata(tmp_path):
    db = _db(tmp_path)
    IngestStage(db).run(vault=str(_vault(tmp_path)))
    p = db.get("32206317")
    assert p["title"] == "First paper on cone repair."   # no [1], no #tags
    assert p["authors"] == "Wang TKM, Griffin BP, et al."
    assert p["journal"] == "Open heart"
    assert p["year"] == 2020
    assert p["doi"] == "10.1136/openhrt-2019-001227"
    assert p["abstract"].startswith("Tricuspid valve disease")
    assert p["triage_tag"] == "core" and p["stream"] == "s2"


def test_import_handles_missing_doi(tmp_path):
    db = _db(tmp_path)
    IngestStage(db).run(vault=str(_vault(tmp_path)))
    p = db.get("18023660")
    assert p["doi"] is None
    assert p["year"] == 2019 and p["journal"] == "Cardiology clinics"
    assert p["triage_tag"] == "maybe" and p["stream"] == "s3a"


def test_reimport_refreshes_metadata_but_keeps_curation(tmp_path):
    db = _db(tmp_path)
    v = _vault(tmp_path)
    IngestStage(db).run(vault=str(v))
    db.update("32206317", triage_tag="keep")             # a later in-app change
    r = IngestStage(db).run(vault=str(v))                # re-import same notes
    assert r["imported"] == 0 and r["updated"] == 2
    assert db.get("32206317")["triage_tag"] == "keep"    # curation preserved
    assert db.get("32206317")["stream"] == "s2"


def test_import_errors_without_vault(tmp_path):
    db = _db(tmp_path)
    assert "error" in IngestStage(db).run(vault="")
    assert "error" in IngestStage(db).run(vault=str(tmp_path / "nope"))


def _two_files(tmp_path, a_text, b_text):
    v = tmp_path / "vault"
    v.mkdir()
    (v / "A_query.md").write_text(a_text, encoding="utf-8")
    (v / "B_query.md").write_text(b_text, encoding="utf-8")
    return v


def test_untagged_first_still_keeps_the_tag(tmp_path):
    # same PMID: untagged in the first file, tagged in the second (the old bug
    # dropped the tag because the untagged copy was inserted first)
    a = "## [1] Paper X, untagged here.\n- **PMID:** [11111111](u)\n"
    b = "## [1] Paper X. #core #s2\n- **PMID:** [11111111](u)\n"
    db = _db(tmp_path)
    r = IngestStage(db).run(vault=str(_two_files(tmp_path, a, b)))
    assert r["imported"] == 1                          # deduped to one paper
    assert db.get("11111111")["triage_tag"] == "core"  # tag preserved
    assert db.get("11111111")["stream"] == "s2"
    assert r["inconsistent"] == []


def test_cross_file_inconsistency_is_reported(tmp_path):
    a = "## [1] Paper X. #core #s2\n- **PMID:** [11111111](u)\n"
    b = "## [1] Paper X. #keep #s3b\n- **PMID:** [11111111](u)\n"
    db = _db(tmp_path)
    r = IngestStage(db).run(vault=str(_two_files(tmp_path, a, b)))
    assert r["imported"] == 1
    assert db.get("11111111")["triage_tag"] == "core"  # first file wins, deterministic
    issues = next(x["issues"] for x in r["inconsistent"] if x["pmid"] == "11111111")
    assert any("triage: core vs keep" in s for s in issues)
    assert any("stream: s2 vs s3b" in s for s in issues)
