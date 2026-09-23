"""Stable opaque paper IDs survive the complete Markdown workflow."""
from __future__ import annotations

import json

from evidica import settings
from evidica.db import Database
from evidica.models import Paper
from evidica.stages.export import ExportStage
from evidica.stages.ingest import IngestStage
from evidica.stages.sync import SyncStage
from evidica.stages.triage import TriageStage
import evidica.stages.sync as syncmod


def _db(path):
    db = Database(path=str(path))
    db.init()
    return db


def test_non_pmid_markdown_export_ingest_triage_and_sync(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(syncmod, "STATE_PATH", tmp_path / "sync-state.json")
    settings.save({"search_streams": [
        {"id": "coverage", "label": "Coverage", "color": "#3366cc"}
    ]})

    paper_id = "evd_12345678-1234-1234-1234-123456789abc"
    source = _db(tmp_path / "source.db")
    source.upsert_paper(Paper(
        pmid=paper_id,
        title="An OpenAlex-only paper",
        authors="Han JP",
        journal="Coverage Journal",
        year=2026,
        doi="10.5555/non-pmid",
        abstract="Exact abstract text survives the round trip.",
        triage_tag="core",
        stream="coverage",
        raw={"source": "openalex", "queries": ["openalex native query"]},
    ))
    source.register_identifier(
        paper_id, "doi", "10.5555/non-pmid", provider="openalex")
    source.register_identifier(
        paper_id, "openalex", "W424242", provider="openalex")

    files = ExportStage(source).to_markdown(source.list(enrich=True))
    assert len(files) == 1
    markdown = next(iter(files.values()))
    assert f"- **Evidica ID:** {paper_id}" in markdown
    assert "**PMID:**" not in markdown
    assert "- **OpenAlex:** W424242" in markdown
    assert "- **Sources:** openalex" in markdown
    assert "- **Query:** openalex native query" in markdown

    vault = tmp_path / "vault"
    vault.mkdir()
    note = vault / "coverage.md"
    note.write_text(markdown, encoding="utf-8")

    restored = _db(tmp_path / "restored.db")
    imported = IngestStage(restored).run(vault=str(vault))
    assert imported["imported"] == 1
    assert imported["skipped_no_identifier"] == 0
    row = restored.get(paper_id, enrich=True)
    assert row["title"] == "An OpenAlex-only paper"
    assert row["triage_tag"] == "core"
    assert row["stream"] == "coverage"
    assert row["external_pmid"] is None
    assert row["identifiers"]["doi"] == ["10.5555/non-pmid"]
    assert row["identifiers"]["openalex"] == ["W424242"]
    assert json.loads(row["raw"])["queries"] == ["openalex native query"]

    # Triage reads the explicit Evidica ID even though there is no PMID line.
    note.write_text(markdown.replace("#core", "#maybe"), encoding="utf-8")
    triage = TriageStage(restored).run(vault=str(vault))
    assert triage == {"updated": 1, "skipped_unknown_pmid": 0}
    assert restored.get(paper_id)["triage_tag"] == "maybe"

    # Establish a last-agreed snapshot, then prove an in-app decision writes
    # back to the same opaque-ID section rather than creating/guessing a PMID.
    sync = SyncStage(restored)
    sync.run(vault=str(vault))
    restored.update(paper_id, triage_tag="keep")
    report = sync.run(vault=str(vault))
    assert any(
        item["pmid"] == paper_id
        and item["field"] == "triage"
        and item["value"] == "keep"
        for item in report["to_md"]
    )
    updated = note.read_text(encoding="utf-8")
    assert "#keep #coverage" in updated
    assert "#maybe" not in updated
    assert f"- **Evidica ID:** {paper_id}" in updated
