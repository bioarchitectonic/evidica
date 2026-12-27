"""Archive + Direct PDF integration contracts (offline and local-only)."""
from io import BytesIO
import hashlib
from pathlib import Path
import sqlite3
from urllib.parse import quote
import zipfile

from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from evidica.models import Paper
from evidica.web import app as appmod
from evidica.web.app import app, evidence_index, manuscripts, pipe


client = TestClient(app)


def _pdf_bytes(*, marker: str = "A", pmid: str | None = None,
               doi: str | None = None, blank: bool = False) -> bytes:
    buf = BytesIO()
    doc = canvas.Canvas(buf, pagesize=letter)
    doc.setTitle(f"Direct evidence {marker}")
    doc.setAuthor("Han JP, Rivera A")
    if not blank:
        doc.setFont("Helvetica-Bold", 14)
        doc.drawString(72, 740, "RESULTS")
        doc.setFont("Helvetica", 11)
        doc.drawString(
            72, 710,
            f"Marker {marker}: ring annuloplasty reduced recurrent tricuspid regurgitation.",
        )
        doc.drawString(72, 690, "Longitudinal follow-up confirmed durable valve repair outcomes.")
        if pmid:
            doc.drawString(72, 670, f"PMID: {pmid}")
        if doi:
            doc.drawString(72, 650, f"DOI: {doi}")
    doc.showPage()
    # Keep fixtures above the existing manual-attachment anti-HTML size guard.
    if not blank:
        doc.setFont("Helvetica", 10)
        doc.drawString(72, 710, f"Source verification page for {marker}.")
    doc.showPage()
    doc.save()
    return buf.getvalue()


def _upload(data: bytes, name: str = "source.pdf"):
    return client.post(
        "/api/manuscript/sources/direct", content=data,
        headers={"content-type": "application/pdf", "x-evidica-filename": name},
    )


def _source_url(source_id: str) -> str:
    return quote(source_id, safe="")


def test_library_archive_filter_stats_and_audit_csv():
    active_id, archived_id = "archive-api-active", "archive-api-hidden"
    pipe.db.upsert_paper(Paper(pmid=active_id, title="Active audit paper", triage_tag="keep"))
    pipe.db.upsert_paper(Paper(pmid=archived_id, title="Archived audit paper", triage_tag="core"))
    before = client.get("/api/stats").json()

    archived = client.post("/api/library/archive", json={
        "pmids": [archived_id], "archived": True,
    })
    assert archived.status_code == 200 and archived.json()["changed"] == 1
    after = client.get("/api/stats").json()
    for key in ("total", "by_stream", "by_triage", "by_pdf"):
        assert after[key] == before[key]

    assert archived_id not in {p["pmid"] for p in client.get("/api/papers").json()}
    assert archived_id in {p["pmid"] for p in
                           client.get("/api/papers?scope=archived").json()}
    assert {active_id, archived_id} <= {p["pmid"] for p in
                                       client.get("/api/papers?scope=all").json()}
    assert "archived_at" not in client.get("/api/export.csv").text.splitlines()[0]
    audit = client.get("/api/export.csv?scope=all").text
    assert "archived_at" in audit.splitlines()[0] and archived_id in audit
    assert client.get(f"/api/citation/{archived_id}").status_code == 404
    assert client.post(f"/api/papers/{archived_id}/download").status_code == 404

    restored = client.post("/api/library/archive", json={
        "pmids": [archived_id], "archived": False,
    })
    assert restored.status_code == 200 and restored.json()["changed"] == 1


def test_archived_library_paper_leaves_citation_snapshot_and_pdf_accessible():
    pmid = "archive-cited-paper"
    pipe.db.upsert_paper(Paper(
        pmid=pmid, title="Durable repair outcomes", authors="Han JP, Rivera A",
        journal="J Valve", year=2024,
    ))
    attached = client.post(
        f"/api/papers/{pmid}/pdf", content=_pdf_bytes(marker="LIBRARY"),
        headers={"content-type": "application/pdf", "x-evidica-filename": "library.pdf"},
    )
    assert attached.status_code == 200 and attached.json()["index_status"] == "ready"
    found = client.post("/api/manuscript/evidence", json={
        "text": "Ring annuloplasty reduced recurrent tricuspid regurgitation.", "limit": 20,
    }).json()["results"]
    result = next(item for item in found if item.get("pmid") == pmid)
    cited = client.post(f"/api/manuscript/citations/{pmid}",
                        json={"passage_id": result["id"]})
    assert cited.status_code == 200

    client.post("/api/library/archive", json={"pmids": [pmid], "archived": True})
    hidden = client.post("/api/manuscript/evidence", json={
        "text": "Ring annuloplasty reduced recurrent tricuspid regurgitation.", "limit": 20,
    }).json()["results"]
    assert pmid not in {item.get("pmid") for item in hidden}
    assert any(ref["pmid"] == pmid for ref in client.get(
        "/api/manuscript/references").json()["references"])
    assert client.get(f"/api/pdf/{pmid}").status_code == 200
    assert client.get(f"/api/pdf/{pmid}/page/1.png").status_code == 200


def test_direct_upload_deduplicates_indexes_confirms_and_cites():
    data = _pdf_bytes(marker="DIRECT-CITE")
    first = _upload(data, "direct-cite.pdf")
    assert first.status_code == 200, first.text
    source = first.json()["source"]
    source_id = source["source_id"]
    assert source_id.startswith("direct:") and source["source_kind"] == "direct"
    assert source["metadata_confirmed"] is False
    assert source["index_status"] == "ready"

    second = _upload(data, "renamed-copy.pdf")
    assert second.status_code == 200
    assert second.json()["deduplicated"] is True
    assert second.json()["source"]["source_id"] == source_id

    results = client.post("/api/manuscript/evidence", json={
        "text": "Ring annuloplasty reduced recurrent tricuspid regurgitation.", "limit": 20,
    }).json()["results"]
    result = next(item for item in results if item["source_id"] == source_id)
    assert result["source_kind"] == "direct" and result["pmid"] is None
    assert result["page"] == 1 and result["boxes"]

    needs_metadata = client.post("/api/manuscript/citations", json={
        "source_id": source_id, "passage_id": result["id"],
    })
    assert needs_metadata.status_code == 409
    assert needs_metadata.json()["code"] == "metadata_required"

    encoded = _source_url(source_id)
    confirmed = client.patch(f"/api/manuscript/sources/{encoded}", json={
        "title": "Direct valve repair evidence", "authors": "Han JP, Rivera A",
        "year": None, "journal": "", "doi": "", "metadata_confirmed": True,
    })
    assert confirmed.status_code == 200, confirmed.text
    cited = client.post("/api/manuscript/citations", json={
        "source_id": source_id, "passage_id": result["id"],
    })
    assert cited.status_code == 200 and "n.d." in cited.json()["inline"]
    opened = client.get(f"/api/manuscript/sources/{encoded}/pdf")
    assert opened.status_code == 200
    assert opened.headers["content-disposition"].startswith("inline")
    assert client.get(f"/api/manuscript/sources/{encoded}/page/1.png").status_code == 200


def test_direct_archive_hides_evidence_but_keeps_known_pdf_access():
    uploaded = _upload(_pdf_bytes(marker="DIRECT-ARCHIVE"), "archive-direct.pdf").json()
    source_id = uploaded["source"]["source_id"]
    encoded = _source_url(source_id)
    archived = client.post("/api/manuscript/sources/archive", json={
        "source_ids": [source_id], "archived": True,
    })
    assert archived.status_code == 200
    assert source_id in {item["source_id"] for item in client.get(
        "/api/manuscript/sources?kind=direct&scope=archived").json()["sources"]}
    hidden = client.post("/api/manuscript/evidence", json={
        "text": "Longitudinal follow-up confirmed durable valve repair outcomes.",
        "limit": 20,
    }).json()["results"]
    assert source_id not in {item["source_id"] for item in hidden}
    assert client.get(f"/api/manuscript/sources/{encoded}/pdf").status_code == 200
    client.post("/api/manuscript/sources/archive", json={
        "source_ids": [source_id], "archived": False,
    })


def test_direct_reupload_repairs_corrupt_content_address_without_restoring_archive():
    data = _pdf_bytes(marker="CONTENT-REPAIR")
    uploaded = _upload(data, "repair.pdf").json()["source"]
    source_id = uploaded["source_id"]
    client.post("/api/manuscript/sources/archive", json={
        "source_ids": [source_id], "archived": True,
    })
    stored = Path(manuscripts.get_source(source_id)["stored_path"])
    stored.write_bytes(b"%PDF-1.4\nexternally corrupted")

    repaired = _upload(data, "repair-again.pdf")
    assert repaired.status_code == 200
    assert repaired.json()["storage_repaired"] is True
    assert repaired.json()["source"]["archived_at"] is not None
    assert hashlib.sha256(stored.read_bytes()).hexdigest() == source_id.split(":", 1)[1]


def test_direct_exact_match_links_to_library_without_duplicate_results():
    pmid, doi = "87654321", "10.5555/evidica.exact"
    pipe.db.upsert_paper(Paper(
        pmid=pmid, title="Canonical Library record", authors="Canonical A",
        journal="Canonical J", year=2025, doi=doi,
    ))
    uploaded = _upload(_pdf_bytes(marker="DIRECT-LINK", pmid=pmid, doi=doi),
                       "link-me.pdf")
    assert uploaded.status_code == 200
    source = uploaded.json()["source"]
    assert source["possible_library_match"]["pmid"] == pmid
    encoded = _source_url(source["source_id"])
    linked = client.post(f"/api/manuscript/sources/{encoded}/link")
    assert linked.status_code == 200, linked.text
    assert linked.json()["source"]["linked_pmid"] == pmid
    assert pipe.db.get(pmid)["pdf_source"] == "direct-link"

    results = client.post("/api/manuscript/evidence", json={
        "text": "Ring annuloplasty reduced recurrent tricuspid regurgitation.", "limit": 20,
    }).json()["results"]
    matching = [item for item in results
                if item.get("pmid") == pmid or item["source_id"] == source["source_id"]]
    assert len(matching) == 1
    assert matching[0]["source_kind"] == "library" and matching[0]["pmid"] == pmid
    assert matching[0]["title"] == "Canonical Library record"


def test_direct_match_suggestions_require_exact_pmid_or_exact_doi():
    pipe.db.upsert_paper(Paper(pmid="61234567", title="PMID-only match"))
    pmid_source = _upload(
        _pdf_bytes(marker="PMID-ONLY", pmid="61234567"), "pmid-only.pdf"
    ).json()["source"]
    assert pmid_source["possible_library_match"]["pmid"] == "61234567"
    assert pmid_source["possible_library_match"]["matched_by"] == "PMID"

    pipe.db.upsert_paper(Paper(
        pmid="W987654321", title="DOI-only match", doi="10.5555/doi.only",
    ))
    doi_source = _upload(
        _pdf_bytes(marker="DOI-ONLY", doi="10.5555/doi.only"), "doi-only.pdf"
    ).json()["source"]
    assert doi_source["possible_library_match"]["pmid"] == "W987654321"
    assert doi_source["possible_library_match"]["matched_by"] == "DOI"

    pipe.db.upsert_paper(Paper(
        pmid="title-only-library", title="Direct evidence TITLE-ONLY",
    ))
    title_only = _upload(
        _pdf_bytes(marker="TITLE-ONLY"), "title-only.pdf"
    ).json()["source"]
    assert title_only["possible_library_match"] is None


def test_direct_pmid_resolves_an_external_identifier_on_an_opaque_paper_id():
    paper_id = "evd_opaque-direct-match"
    external_pmid = "69876543"
    pipe.db.upsert_paper(Paper(
        pmid=paper_id,
        title="Opaque-ID Library record",
        authors="Identity A",
    ))
    pipe.db.register_identifier(
        paper_id, "pmid", external_pmid, provider="europepmc")

    uploaded = _upload(
        _pdf_bytes(marker="OPAQUE-ID", pmid=external_pmid),
        "opaque-id.pdf",
    )
    assert uploaded.status_code == 200
    source = uploaded.json()["source"]
    match = source["possible_library_match"]
    assert match["paper_id"] == paper_id
    assert match["pmid"] == paper_id  # compatibility key is the local key
    assert match["matched_by"] == "PMID"

    linked = client.post(
        f"/api/manuscript/sources/{_source_url(source['source_id'])}/link")
    assert linked.status_code == 200, linked.text
    assert linked.json()["source"]["linked_pmid"] == paper_id
    assert pipe.db.get(paper_id)["pdf_source"] == "direct-link"


def test_direct_doi_match_preserves_a_valid_terminal_parenthesis():
    paper_id = "evd_parenthetical-doi"
    doi = "10.1234/evidence(test)"
    pipe.db.upsert_paper(Paper(
        pmid=paper_id,
        title="Parenthetical DOI record",
        doi=doi,
    ))

    match = appmod._possible_library_match({"doi": f"https://doi.org/{doi}"})

    assert match is not None
    assert match["paper_id"] == paper_id
    assert match["matched_by"] == "DOI"


def test_link_never_replaces_a_different_existing_library_pdf():
    pmid, doi = "62345678", "10.5555/pdf.conflict"
    pipe.db.upsert_paper(Paper(
        pmid=pmid, title="Existing PDF record", authors="Existing A", doi=doi,
    ))
    original_pdf = _pdf_bytes(marker="EXISTING-LIBRARY")
    attached = client.post(
        f"/api/papers/{pmid}/pdf", content=original_pdf,
        headers={"content-type": "application/pdf",
                 "x-evidica-filename": "existing.pdf"},
    )
    assert attached.status_code == 200
    original_path = Path(pipe.db.get(pmid)["pdf_path"])
    original_hash = hashlib.sha256(original_path.read_bytes()).hexdigest()

    direct = _upload(
        _pdf_bytes(marker="DIFFERENT-DIRECT", doi=doi), "different.pdf"
    ).json()["source"]
    response = client.post(
        f"/api/manuscript/sources/{_source_url(direct['source_id'])}/link")
    assert response.status_code == 409
    assert response.json()["code"] == "library_pdf_conflict"
    assert manuscripts.get_source(direct["source_id"])["linked_pmid"] is None
    assert Path(pipe.db.get(pmid)["pdf_path"]) == original_path
    assert hashlib.sha256(original_path.read_bytes()).hexdigest() == original_hash


def test_library_clear_preserves_direct_source_index_and_manuscript():
    uploaded = _upload(_pdf_bytes(marker="CLEAR-SAFE"), "clear-safe.pdf").json()
    source_id = uploaded["source"]["source_id"]
    assert evidence_index.document(source_id)
    draft = client.get("/api/manuscript").json()
    saved = client.put("/api/manuscript", json={
        "title": "Clear-safe manuscript", "body": "Direct PDF sources must survive.",
        "citation_style": "apa", "revision": draft["revision"],
    })
    assert saved.status_code == 200
    pipe.db.upsert_paper(Paper(pmid="clear-only-library", title="Temporary"))

    cleared = client.post("/api/library/clear")
    assert cleared.status_code == 200
    assert pipe.db.get("clear-only-library") is None
    assert manuscripts.get_source(source_id) is not None
    assert evidence_index.document(source_id) is not None
    assert client.get("/api/manuscript").json()["body"] == "Direct PDF sources must survive."
    backup = Path(cleared.json()["backup_path"]).name
    restored = client.post("/api/library/restore", json={"backup": backup})
    assert restored.status_code == 200, restored.text
    assert manuscripts.get_source(source_id) is not None
    assert evidence_index.document(source_id) is not None
    assert client.get("/api/manuscript").json()["body"] == "Direct PDF sources must survive."


def test_restore_reconciles_a_link_created_after_the_backup():
    pmid = "76543210"
    pipe.db.upsert_paper(Paper(
        pmid=pmid, title="Pre-link canonical metadata", authors="Library Author",
        year=2023, doi="10.5555/prelink.restore",
    ))
    cleared = client.post("/api/library/clear").json()
    backup = Path(cleared["backup_path"]).name
    assert client.post("/api/library/restore", json={"backup": backup}).status_code == 200

    uploaded = _upload(_pdf_bytes(
        marker="RESTORE-LINK", pmid=pmid, doi="10.5555/prelink.restore"),
        "restore-link.pdf",
    ).json()
    source_id = uploaded["source"]["source_id"]
    encoded = _source_url(source_id)
    assert client.post(f"/api/manuscript/sources/{encoded}/link").status_code == 200
    assert evidence_index.document(pmid) is not None

    restored = client.post("/api/library/restore", json={"backup": backup})
    assert restored.status_code == 200, restored.text
    paper = pipe.db.get(pmid)
    assert paper["pdf_source"] == "direct-link" and Path(paper["pdf_path"]).is_file()
    assert evidence_index.document(source_id) is not None
    assert evidence_index.document(pmid) is not None
    results = client.post("/api/manuscript/evidence", json={
        "text": "Ring annuloplasty reduced recurrent tricuspid regurgitation.", "limit": 20,
    }).json()["results"]
    matching = [item for item in results
                if item.get("pmid") == pmid or item["source_id"] == source_id]
    assert len(matching) == 1 and matching[0]["pmid"] == pmid


def test_corrupt_restore_is_rejected_without_replacing_current_library(tmp_path):
    pmid = "restore-safety-current"
    pipe.db.upsert_paper(Paper(pmid=pmid, title="Keep current Library"))
    backup_dir = Path(pipe.db.path).parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    corrupt = backup_dir / "evidica_corrupt_test.db"
    corrupt.write_bytes(b"not a sqlite database")
    try:
        response = client.post("/api/library/restore", json={"backup": corrupt.name})
        assert response.status_code == 422
        assert pipe.db.get(pmid)["title"] == "Keep current Library"
    finally:
        corrupt.unlink(missing_ok=True)


def test_a_rejected_restore_closes_the_backup_it_checked(monkeypatch):
    # Windows cannot delete or replace a file that is still open.
    backup_dir = Path(pipe.db.path).parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    corrupt = backup_dir / "evidica_corrupt_open_test.db"
    corrupt.write_bytes(b"not a sqlite database")
    closed, connect = [], sqlite3.connect

    class Tracked(sqlite3.Connection):
        def close(self):
            closed.append(self.name)
            super().close()

    def tracked(database, *args, **kwargs):
        conn = connect(database, *args, factory=Tracked, **kwargs)
        conn.name = str(database)
        return conn

    monkeypatch.setattr(sqlite3, "connect", tracked)
    try:
        response = client.post("/api/library/restore", json={"backup": corrupt.name})
        assert response.status_code == 422
        assert any(corrupt.name in name for name in closed)
    finally:
        corrupt.unlink(missing_ok=True)


def test_archived_paper_is_only_in_all_scope_csv_not_markdown_or_citations(
        tmp_path, monkeypatch):
    active_id, archived_id = "export-active", "export-archived"
    for pmid, title in ((active_id, "Active export paper"),
                        (archived_id, "Archived export paper")):
        pipe.db.upsert_paper(Paper(
            pmid=pmid, title=title, authors="Export A", year=2024,
            triage_tag="core", stream="s2",
        ))
    pipe.db.set_archived([archived_id], True)

    csv_path = tmp_path / "audit.csv"
    monkeypatch.setattr(appmod, "_choose_save_path", lambda _default, default_dir=None: str(csv_path))
    csv_result = client.post("/api/export?format=csv&scope=all").json()
    csv_text = csv_path.read_text(encoding="utf-8")
    assert csv_result["count"] >= 2
    assert "archived_at" in csv_text.splitlines()[0]
    assert active_id in csv_text and archived_id in csv_text

    md_path = tmp_path / "working-set.zip"
    monkeypatch.setattr(appmod, "_choose_save_path", lambda _default, default_dir=None: str(md_path))
    md_result = client.post("/api/export?format=md&scope=all").json()
    assert "error" not in md_result
    with zipfile.ZipFile(md_path) as archive:
        markdown = "\n".join(
            archive.read(name).decode("utf-8") for name in archive.namelist()
            if name.endswith(".md") and name != "README.md"
        )
    assert active_id in markdown and archived_id not in markdown

    citation_path = tmp_path / "references.zip"
    monkeypatch.setattr(appmod, "_choose_save_path", lambda _default, default_dir=None: str(citation_path))
    citation_result = client.post("/api/export-citations", json={
        "pmids": [active_id, archived_id], "style": "apa",
    }).json()
    assert citation_result["count"] == 1
    with zipfile.ZipFile(citation_path) as archive:
        bundle = "\n".join(
            archive.read(name).decode("utf-8") for name in archive.namelist()
        )
    assert active_id in bundle and archived_id not in bundle


def test_direct_pdf_validation_limit_and_needs_ocr(monkeypatch):
    invalid = _upload(b"<html>not a pdf</html>", "fake.pdf")
    assert invalid.status_code == 400

    monkeypatch.setattr(appmod, "MAX_PDF_BYTES", 64)
    too_large = _upload(_pdf_bytes(marker="OVERSIZE"), "too-large.pdf")
    assert too_large.status_code == 413
    monkeypatch.setattr(appmod, "MAX_PDF_BYTES", 100 * 1024 * 1024)

    blank = _upload(_pdf_bytes(marker="BLANK", blank=True), "scan.pdf")
    assert blank.status_code == 200
    assert blank.json()["source"]["index_status"] == "needs_ocr"
