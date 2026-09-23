"""Bidirectional Obsidian <-> Evidica sync (SyncStage) + heading-scope read.

Every test uses a throwaway DB (tmp_path) and a throwaway vault, and resets the
sync snapshot, so nothing here touches real notes or the real library.
"""
import os
import time

import pytest

from evidica.db import Database
from evidica.models import Paper
from evidica.stages.sync import SyncStage, reset_state
from evidica.stages.triage import TriageStage
from evidica import settings

# The scraper-export layout: tags on the ## heading, PMID on a bullet below it.
SAMPLE = """# Ebstein review

## [1] First paper on cone repair. #core #s2
- **PMID:** [12345678](https://pubmed.ncbi.nlm.nih.gov/12345678/)

Abstract mentioning 2020 and 6808 patients, no stray PMIDs here.

## [2] Second paper. #keep #s2
- **PMID:** [23456789](https://pubmed.ncbi.nlm.nih.gov/23456789/)

## [3] Untagged paper.
- **PMID:** [34567890](https://pubmed.ncbi.nlm.nih.gov/34567890/)
"""


@pytest.fixture(autouse=True)
def _clean():
    reset_state()
    settings.save({"search_streams": [{"id": "s2", "label": "S2", "color": "#3366cc"}]})
    yield
    reset_state()


def _db(tmp_path):
    db = Database(path=str(tmp_path / "t.db"))
    db.init()
    for p in ("12345678", "23456789", "34567890"):
        db.upsert_paper(Paper(pmid=p, title="x"))
    return db


def _vault(tmp_path, text=SAMPLE):
    v = tmp_path / "vault"
    v.mkdir(exist_ok=True)
    f = v / "note.md"
    f.write_text(text, encoding="utf-8")
    return v, f


def _heading(f, n):
    for ln in f.read_text(encoding="utf-8").splitlines():
        if ln.startswith(f"## [{n}]"):
            return ln
    return None


def _touch(f, when):
    os.utime(f, (when, when))


# ---- heading-scope read (the foundation) ------------------------------
def test_heading_scope_read(tmp_path):
    db = _db(tmp_path)
    v, f = _vault(tmp_path)
    r = TriageStage(db).run(vault=str(v))
    assert r == {"updated": 2, "skipped_unknown_pmid": 0}
    assert db.get("12345678")["triage_tag"] == "core" and db.get("12345678")["stream"] == "s2"
    assert db.get("23456789")["triage_tag"] == "keep"
    assert db.get("34567890")["triage_tag"] is None     # heading [3] had no tags


# ---- bidirectional ----------------------------------------------------
def test_import_md_to_db_leaves_notes_untouched(tmp_path):
    db = _db(tmp_path)
    v, f = _vault(tmp_path)
    before = f.read_text(encoding="utf-8")
    r = SyncStage(db).run(vault=str(v))
    assert {x["pmid"] for x in r["to_db"] if x["field"] == "triage"} == {"12345678", "23456789"}
    assert r["to_md"] == [] and r["conflicts"] == []
    assert f.read_text(encoding="utf-8") == before          # import never writes notes
    assert db.get("12345678")["triage_tag"] == "core"


def test_ui_change_writes_back_to_obsidian(tmp_path):
    db = _db(tmp_path)
    v, f = _vault(tmp_path)
    sync = SyncStage(db)
    sync.run(vault=str(v))                                   # import
    db.update("12345678", triage_tag="keep")                # simulate a chip click
    r = sync.run(vault=str(v))
    assert any(x["pmid"] == "12345678" and x["value"] == "keep" for x in r["to_md"])
    h = _heading(f, 1)
    assert "#keep" in h and "#core" not in h and "#s2" in h  # only the verdict token changed


def test_obsidian_change_writes_back_to_db(tmp_path):
    db = _db(tmp_path)
    v, f = _vault(tmp_path)
    sync = SyncStage(db)
    sync.run(vault=str(v))
    f.write_text(f.read_text(encoding="utf-8").replace(
        "Second paper. #keep #s2", "Second paper. #maybe #s2"), encoding="utf-8")
    _touch(f, time.time() + 10)
    r = sync.run(vault=str(v))
    assert db.get("23456789")["triage_tag"] == "maybe"
    assert any(x["pmid"] == "23456789" and x["value"] == "maybe" for x in r["to_db"])


def test_clearing_tag_in_note_propagates_to_db(tmp_path):
    db = _db(tmp_path)
    v, f = _vault(tmp_path)
    sync = SyncStage(db)
    sync.run(vault=str(v))
    f.write_text(f.read_text(encoding="utf-8").replace(
        "First paper on cone repair. #core #s2",
        "First paper on cone repair. #s2"), encoding="utf-8")     # drop #core in the note
    _touch(f, time.time() + 10)
    sync.run(vault=str(v))
    assert db.get("12345678")["triage_tag"] is None          # note edit honored
    assert db.get("12345678")["stream"] == "s2"              # stream untouched


def test_clearing_verdict_in_ui_does_not_delete_note_tag(tmp_path):
    db = _db(tmp_path)
    v, f = _vault(tmp_path)
    sync = SyncStage(db)
    sync.run(vault=str(v))
    h_before = _heading(f, 1)
    db.update("12345678", triage_tag=None)                   # clear in the UI
    sync.run(vault=str(v))
    assert _heading(f, 1) == h_before                        # note's #core preserved
    assert db.get("12345678")["triage_tag"] is None          # cleared state stays in DB


def test_ui_tags_a_previously_untagged_paper(tmp_path):
    db = _db(tmp_path)
    v, f = _vault(tmp_path)
    sync = SyncStage(db)
    sync.run(vault=str(v))
    assert "#core" not in _heading(f, 3)
    db.update("34567890", triage_tag="core")
    r = sync.run(vault=str(v))
    assert "#core" in _heading(f, 3)                         # tag appended to heading
    assert any(x["pmid"] == "34567890" and x["value"] == "core" for x in r["to_md"])


def test_conflict_md_newer_wins(tmp_path):
    db = _db(tmp_path)
    v, f = _vault(tmp_path)
    sync = SyncStage(db)
    sync.run(vault=str(v))
    db.update("12345678", triage_tag="maybe")                # UI says maybe
    f.write_text(f.read_text(encoding="utf-8").replace(
        "First paper on cone repair. #core #s2",
        "First paper on cone repair. #keep #s2"), encoding="utf-8")   # note says keep
    _touch(f, time.time() + 999)                             # note edited most recently
    r = sync.run(vault=str(v))
    assert any(c["pmid"] == "12345678" and c["winner"] == "md" for c in r["conflicts"])
    assert db.get("12345678")["triage_tag"] == "keep"


def test_conflict_db_newer_wins(tmp_path):
    db = _db(tmp_path)
    v, f = _vault(tmp_path)
    sync = SyncStage(db)
    sync.run(vault=str(v))
    f.write_text(f.read_text(encoding="utf-8").replace(
        "First paper on cone repair. #core #s2",
        "First paper on cone repair. #keep #s2"), encoding="utf-8")
    _touch(f, time.time() - 999)                             # note edit is old
    db.update("12345678", triage_tag="maybe")               # UI edit is newer
    r = sync.run(vault=str(v))
    assert any(c["pmid"] == "12345678" and c["winner"] == "db" for c in r["conflicts"])
    assert "#maybe" in _heading(f, 1)                        # db value written into note
    assert db.get("12345678")["triage_tag"] == "maybe"


def test_paper_not_in_any_note_is_reported_not_injected(tmp_path):
    db = _db(tmp_path)
    v, f = _vault(tmp_path)
    sync = SyncStage(db)
    sync.run(vault=str(v))
    db.upsert_paper(Paper(pmid="99999999", title="ghost"))   # in library, not in notes
    db.update("99999999", triage_tag="core")
    r = sync.run(vault=str(v))
    assert any(x.get("note") and x["pmid"] == "99999999" for x in r["to_md"])
    assert db.get("99999999")["triage_tag"] == "core"        # untouched, no crash


def test_idempotent_resync_is_noop(tmp_path):
    db = _db(tmp_path)
    v, f = _vault(tmp_path)
    sync = SyncStage(db)
    sync.run(vault=str(v))
    r = sync.run(vault=str(v))
    assert r["to_db"] == [] and r["to_md"] == [] and r["conflicts"] == [] and r["errors"] == []


def test_dry_run_writes_nothing(tmp_path):
    db = _db(tmp_path)
    v, f = _vault(tmp_path)
    sync = SyncStage(db)
    sync.run(vault=str(v))
    db.update("12345678", triage_tag="keep")
    before = f.read_text(encoding="utf-8")
    r = sync.run(vault=str(v), dry_run=True)
    assert any(x["pmid"] == "12345678" and x["value"] == "keep" for x in r["to_md"])
    assert f.read_text(encoding="utf-8") == before           # note untouched in preview
    # preview didn't advance the snapshot, so a real sync still has the work to do
    r2 = sync.run(vault=str(v))
    assert any(x["pmid"] == "12345678" for x in r2["to_md"])


def test_readonly_note_is_reported_and_retried(tmp_path):
    db = _db(tmp_path)
    v, f = _vault(tmp_path)
    sync = SyncStage(db)
    sync.run(vault=str(v))
    db.update("12345678", triage_tag="keep")
    os.chmod(f, 0o444)
    try:
        r = sync.run(vault=str(v))
        if not r["errors"]:
            pytest.skip("filesystem does not enforce read-only for the owner")
        assert any(e["file"].endswith("note.md") for e in r["errors"])
        os.chmod(f, 0o644)
        r2 = sync.run(vault=str(v))                          # snapshot wasn't advanced -> retry
        assert "#keep" in _heading(f, 1)
        assert any(x["pmid"] == "12345678" and x["value"] == "keep" for x in r2["to_md"])
    finally:
        os.chmod(f, 0o644)


def test_untagged_duplicate_across_files_stays_silent(tmp_path):
    # the real-world case: a paper tagged in one query file, untagged where the
    # same PMID recurs in another. After import the DB has the verdict; sync must
    # NOT try to write it into the untagged copy.
    reset_state()
    settings.save({"search_streams": [{"id": "s1", "label": "S1", "color": "#3366cc"}]})
    v = tmp_path / "vault"
    v.mkdir()
    (v / "A.md").write_text("## [1] X. #core #s1\n- **PMID:** [12345678](u)\n", encoding="utf-8")
    (v / "B.md").write_text("## [1] X again, untagged.\n- **PMID:** [12345678](u)\n", encoding="utf-8")
    db = Database(path=str(tmp_path / "t.db"))
    db.init()
    db.upsert_paper(Paper(pmid="12345678", title="x", triage_tag="core", stream="s1"))
    r = SyncStage(db).run(vault=str(v))
    assert r["to_md"] == [] and r["to_db"] == [] and r["conflicts"] == []
    reset_state()
