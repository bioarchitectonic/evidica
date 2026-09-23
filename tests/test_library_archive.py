"""Archive is reversible local organization, independent of screening state."""
import sqlite3

import pytest

from evidica.db import Database
from evidica.models import Paper
from evidica.stages.ingest import IngestStage
from evidica.stages.search import SearchStage
from evidica.stages.sync import SyncStage, reset_state
from evidica.stages.triage import TriageStage


def _db(tmp_path):
    db = Database(path=str(tmp_path / "evidica.db"))
    db.init()
    return db


def test_fresh_database_has_archive_column_without_migration_backup(tmp_path):
    db = _db(tmp_path)
    with db.conn() as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(papers)")}
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    assert "archived_at" in columns
    assert version == 3
    assert not (tmp_path / "backups").exists()


def test_legacy_database_is_backed_up_once_and_all_rows_stay_active(tmp_path):
    path = tmp_path / "evidica.db"
    legacy = sqlite3.connect(path)
    legacy.executescript("""
        CREATE TABLE papers (
            pmid TEXT PRIMARY KEY,
            title TEXT, authors TEXT, journal TEXT, year INTEGER,
            doi TEXT, abstract TEXT, stream TEXT, triage_tag TEXT,
            pdf_status TEXT DEFAULT 'none', pdf_path TEXT, pdf_source TEXT,
            notes_status TEXT DEFAULT 'none', raw TEXT,
            created_at REAL, updated_at REAL
        );
    """)
    legacy.executemany(
        "INSERT INTO papers (pmid,title,pdf_status,raw) VALUES (?,?,?,?)",
        [(str(i), f"Paper {i}", "none", "{}") for i in range(15)],
    )
    legacy.commit()
    legacy.close()

    db = Database(path=str(path))
    db.init()
    assert len(db.list(scope="active")) == 15
    assert db.list(scope="archived") == []
    assert all(row["archived_at"] is None for row in db.list(scope="all"))

    backups = list((tmp_path / "backups").glob("evidica_before_schema_v2_*.db"))
    assert len(backups) == 1
    backup = sqlite3.connect(backups[0])
    try:
        old_columns = {row[1] for row in backup.execute("PRAGMA table_info(papers)")}
        assert "archived_at" not in old_columns
        assert backup.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 15
    finally:
        backup.close()

    db.init()
    assert len(list((tmp_path / "backups").glob(
        "evidica_before_schema_v2_*.db"))) == 1


def test_archive_restore_scopes_and_stats_keep_screening_totals(tmp_path):
    db = _db(tmp_path)
    db.upsert_paper(Paper(pmid="1", title="Active", triage_tag="core"))
    db.upsert_paper(Paper(pmid="2", title="To archive", triage_tag="keep"))
    updated_at = db.get("2")["updated_at"]

    assert db.set_archived(["2", "missing", "2"], True) == 1
    archived_at = db.get("2")["archived_at"]
    assert db.get("2")["updated_at"] == updated_at
    assert db.set_archived(["2"], True) == 0
    assert db.get("2")["archived_at"] == archived_at
    assert {row["pmid"] for row in db.list(scope="active")} == {"1"}
    assert {row["pmid"] for row in db.list(scope="archived")} == {"2"}
    assert {row["pmid"] for row in db.list(scope="all")} == {"1", "2"}
    # Backwards-compatible data-layer default remains the complete audit set.
    assert {row["pmid"] for row in db.list()} == {"1", "2"}

    stats = db.stats()
    assert stats["total"] == 2
    assert stats["active"] == 1 and stats["archived"] == 1
    assert stats["by_triage"] == {"core": 1, "keep": 1}

    assert db.set_archived(["2"], False) == 1
    assert db.set_archived(["2"], False) == 0
    assert db.get("2")["archived_at"] is None
    assert db.get("2")["updated_at"] == updated_at
    assert db.stats()["active"] == 2


def test_invalid_archive_scope_is_rejected(tmp_path):
    db = _db(tmp_path)
    with pytest.raises(ValueError, match="scope"):
        db.list(scope="deleted")


def test_upsert_and_research_preserve_archive_and_report_rediscovery(tmp_path,
                                                                    monkeypatch):
    db = _db(tmp_path)
    db.upsert_paper(Paper(pmid="old", title="Old title", triage_tag="core"))
    db.upsert_paper(Paper(pmid="active", title="Existing active"))
    db.set_archived(["old"], True)
    archived_at = db.get("old")["archived_at"]

    stage = SearchStage(db)
    monkeypatch.setattr(stage, "_fetch", lambda *_args: [
        Paper(pmid="old", title="Refreshed archived"),
        Paper(pmid="active", title="Refreshed active"),
        Paper(pmid="new", title="New result"),
    ])
    result = stage.run(query="valve")

    assert result == {
        "query": "valve", "stream": None, "engine": "pubmed", "found": 3,
        "added": 1, "existing": 1, "archived_matches": 1,
    }
    old = db.get("old")
    assert old["title"] == "Refreshed archived"
    assert old["triage_tag"] == "core"
    assert old["archived_at"] == archived_at
    assert db.get("new")["archived_at"] is None


def test_import_and_sync_preserve_archive_state(tmp_path):
    db = _db(tmp_path)
    pmid = "12345678"
    db.upsert_paper(Paper(pmid=pmid, title="Before import"))
    db.set_archived([pmid], True)
    archived_at = db.get(pmid)["archived_at"]
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "review.md").write_text(
        "## [1] Refreshed from notes. #core\n"
        "- **Authors:** Han JP\n"
        "- **PMID:** [12345678](https://pubmed.ncbi.nlm.nih.gov/12345678/)\n",
        encoding="utf-8",
    )

    imported = IngestStage(db).run(vault=str(vault))
    assert imported["updated"] == 1
    assert db.get(pmid)["archived_at"] == archived_at

    triaged = TriageStage(db).run(vault=str(vault))
    assert triaged["updated"] == 1
    assert db.get(pmid)["archived_at"] == archived_at

    reset_state()
    try:
        synced = SyncStage(db).run(vault=str(vault))
        assert "error" not in synced
        assert db.get(pmid)["triage_tag"] == "core"
        assert db.get(pmid)["archived_at"] == archived_at
    finally:
        reset_state()
