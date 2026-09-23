"""Manuscript + local evidence retrieval (offline; no model and no network)."""
from pathlib import Path
import hashlib
import json
import sqlite3

import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from evidica.evidence import (EvidenceIndex, direct_source_id,
                              extract_pdf_metadata, extract_pdf_passages,
                              render_pdf_page, tokenize)
from evidica.manuscript import ManuscriptStore, RevisionConflict


def _fixture_pdf(path: Path) -> Path:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, 740, "INTRODUCTION")
    c.setFont("Helvetica", 11)
    c.drawString(72, 710, "This study examined surgical repair outcomes in adults.")
    c.showPage()
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, 740, "RESULTS")
    c.setFont("Helvetica", 11)
    c.drawString(72, 710, "Ring annuloplasty reduced recurrent tricuspid regurgitation.")
    c.drawString(72, 692, "Five-year survival was higher in the repair cohort.")
    c.showPage()
    c.save()
    return path


def test_pdf_extract_preserves_exact_page_section_and_boxes(tmp_path):
    pdf = _fixture_pdf(tmp_path / "paper.pdf")
    passages, pages = extract_pdf_passages(pdf)
    assert pages == 2
    result = next(p for p in passages if "annuloplasty" in p["text"].lower())
    assert result["page"] == 2
    assert result["section"] == "Results"
    assert result["boxes"] and all(b["x1"] > b["x0"] for b in result["boxes"])


def test_pdf_page_renderer_returns_png(tmp_path):
    pdf = _fixture_pdf(tmp_path / "paper.pdf")
    image = render_pdf_page(pdf, 2, scale=1.0)
    assert image.startswith(b"\x89PNG\r\n\x1a\n")


def _passage(text, page=1, order=1, section="Results"):
    return {"page": page, "passage_order": order, "section": section,
            "text": text, "normalized": " ".join(tokenize(text)),
            "boxes": [{"x0": 10, "top": 20, "x1": 200, "bottom": 35}],
            "page_width": 612, "page_height": 792,
            "token_count": len(text.split())}


def test_bm25_body_match_outranks_unrelated_metadata(tmp_path):
    idx = EvidenceIndex(tmp_path / "index.db")
    pdf = tmp_path / "source.pdf"
    pdf.write_bytes(b"%PDF-1.4\n" + b"x" * 2200)
    idx.replace("p1", pdf, [_passage(
        "Ring annuloplasty reduced recurrent tricuspid regurgitation after repair.")], 1)
    idx.replace("p2", pdf, [_passage(
        "Quantum circuit noise was measured across superconducting qubits.")], 1)
    papers = {
        "p1": {"pmid": "p1", "title": "Valve repair outcomes", "abstract": "Tricuspid repair"},
        "p2": {"pmid": "p2", "title": "Tricuspid annuloplasty review", "abstract": "Cardiac metadata only"},
    }
    results = idx.search("recurrent regurgitation after ring annuloplasty", papers)
    assert results and results[0]["pmid"] == "p1"
    assert results[0]["page"] == 1 and results[0]["boxes"]


def test_empty_extraction_is_explicit_needs_ocr(tmp_path):
    idx = EvidenceIndex(tmp_path / "index.db")
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4\n" + b"x" * 2200)
    document = idx.replace("scan", pdf, [], 3, "scan.pdf")
    assert document["status"] == "needs_ocr"
    assert document["passage_count"] == 0 and document["error"]


def test_manuscript_revision_and_citation_snapshot(tmp_path):
    store = ManuscriptStore(tmp_path / "manuscripts.db")
    draft = store.get()
    saved = store.save(title="Draft", body="A user-written claim.",
                       expected_revision=draft["revision"])
    assert saved["revision"] == 1 and saved["body"] == "A user-written claim."
    try:
        store.save(title="Stale", body="x", expected_revision=0)
    except RevisionConflict as exc:
        assert exc.current["body"] == "A user-written claim."
    else:
        raise AssertionError("expected revision conflict")

    paper = {"pmid": "123", "title": "Repair outcomes", "authors": "Wang TKM, Griffin BP",
             "journal": "J Surg", "year": 2021, "doi": "10.1/test"}
    evidence = {"id": 7, "text": "Exact source sentence.", "page": 4,
                "section": "Results", "document_sha256": "abc", "boxes": []}
    ref = store.register_reference(paper, evidence)
    assert ref["inline"] == "(Wang & Griffin, 2021)"
    assert len(ref["references"]) == 1
    assert len(store.register_reference(paper, evidence)["references"]) == 1
    with store.conn() as connection:
        snapshot = connection.execute(
            "SELECT quote_snapshot,page_snapshot,document_sha256 "
            "FROM citation_evidence WHERE manuscript_id='main' AND pmid='123'"
        ).fetchone()
    assert tuple(snapshot) == ("Exact source sentence.", 4, "abc")

    assert store.remove_reference("123") is True
    assert store.references() == []
    with store.conn() as connection:
        preserved = connection.execute(
            "SELECT quote_snapshot FROM citation_evidence "
            "WHERE manuscript_id='main' AND pmid='123'"
        ).fetchone()
        removed_at = connection.execute(
            "SELECT removed_at FROM manuscript_references "
            "WHERE manuscript_id='main' AND pmid='123'"
        ).fetchone()[0]
    assert preserved[0] == "Exact source sentence." and removed_at is not None
    assert store.register_reference(paper, evidence)["references"]


def test_existing_reference_table_migrates_to_soft_removal_without_data_loss(tmp_path):
    path = tmp_path / "legacy-manuscripts.db"
    with sqlite3.connect(path) as connection:
        connection.executescript("""
            CREATE TABLE manuscript_references (
                manuscript_id TEXT NOT NULL, pmid TEXT NOT NULL,
                sort_order INTEGER NOT NULL, inline_snapshot TEXT NOT NULL,
                reference_snapshot TEXT NOT NULL, paper_snapshot TEXT NOT NULL,
                created_at REAL NOT NULL, PRIMARY KEY(manuscript_id,pmid)
            );
        """)
        connection.execute(
            "INSERT INTO manuscript_references VALUES (?,?,?,?,?,?,?)",
            ("main", "legacy-ref", 1, "(Legacy, 2020)", "Legacy reference",
             json.dumps({"pmid": "legacy-ref", "title": "Legacy"}), 1.0),
        )
    store = ManuscriptStore(path)
    with store.conn() as connection:
        columns = {row[1] for row in connection.execute(
            "PRAGMA table_info(manuscript_references)")}
    assert "removed_at" in columns
    assert store.references()[0]["pmid"] == "legacy-ref"


def test_direct_source_metadata_crud_archive_link_and_dedupe(tmp_path):
    store = ManuscriptStore(tmp_path / "manuscripts.db")
    digest = "a" * 64
    source, created = store.register_source(
        sha256=digest, filename="uploaded.pdf", stored_path=tmp_path / "stored.pdf",
        suggestions={"title": "Suggested title", "authors": "Han JP", "year": 2026,
                     "doi": "https://doi.org/10.1000/example", "detected_pmid": "12345"},
    )
    assert created and source["source_id"] == direct_source_id(digest)
    assert source["doi"] == "10.1000/example"
    duplicate, created = store.register_source(
        sha256=digest, filename="renamed.pdf", stored_path=tmp_path / "other.pdf")
    assert not created and duplicate["filename"] == "uploaded.pdf"

    confirmed = store.update_source(
        source["source_id"], title="Verified title", authors="Han JP, Kim A",
        year="", journal="Verified Journal", metadata_confirmed=True)
    assert confirmed["metadata_confirmed"] and confirmed["year"] is None
    assert store.source_as_paper(source["source_id"])["pmid"] == source["source_id"]

    archived = store.archive_sources([source["source_id"]], True)[0]
    assert archived["archived"]
    archived_duplicate, created = store.register_source(
        sha256=digest, filename="replacement.pdf", stored_path=tmp_path / "replacement.pdf")
    assert not created and archived_duplicate["archived"]
    assert archived_duplicate["stored_path"] == source["stored_path"]
    assert store.list_sources("active") == []
    assert store.list_sources("archived")[0]["source_id"] == source["source_id"]
    restored = store.archive_sources([source["source_id"]], False)[0]
    assert not restored["archived"]
    linked = store.link_source(source["source_id"], "998877")
    assert linked["linked_pmid"] == "998877"
    assert store.list_sources("active", include_linked=False) == []


def test_direct_source_reregistration_repairs_only_a_stale_verified_path(tmp_path):
    store = ManuscriptStore(tmp_path / "manuscripts.db")
    payload = b"%PDF-1.4\nidentical immutable content\n%%EOF\n"
    digest = hashlib.sha256(payload).hexdigest()
    old_path = tmp_path / "old-location.pdf"
    old_path.write_bytes(payload)
    source, created = store.register_source(
        sha256=digest, filename="original.pdf", stored_path=old_path,
        suggestions={"title": "Original title", "authors": "Han JP"},
    )
    assert created
    store.update_source(source["source_id"], title="Confirmed title",
                        authors="Han JP", metadata_confirmed=True)
    store.archive_sources([source["source_id"]], True)
    store.link_source(source["source_id"], "998877")
    created_at = store.get_source(source["source_id"])["created_at"]

    old_path.unlink()
    new_path = tmp_path / "new-location.pdf"
    new_path.write_bytes(payload)
    repaired, created = store.register_source(
        sha256=digest, filename="renamed.pdf", stored_path=new_path,
        suggestions={"title": "Replacement suggestion", "authors": "Other"},
    )

    assert not created
    assert repaired["stored_path"] == str(new_path)
    assert repaired["filename"] == "original.pdf"
    assert repaired["title"] == "Confirmed title"
    assert repaired["metadata_confirmed"]
    assert repaired["archived"]
    assert repaired["linked_pmid"] == "998877"
    assert repaired["created_at"] == created_at


def test_direct_source_confirmation_requires_title_and_authors(tmp_path):
    store = ManuscriptStore(tmp_path / "manuscripts.db")
    source, _ = store.register_source(
        sha256="b" * 64, filename="blank.pdf", stored_path=tmp_path / "blank.pdf")
    try:
        store.update_source(source["source_id"], metadata_confirmed=True)
    except ValueError as exc:
        assert "Title" in str(exc)
    else:
        raise AssertionError("confirmation should require citation metadata")


def test_pdf_info_and_explicit_opening_page_identifiers_are_suggested(tmp_path):
    path = tmp_path / "metadata.pdf"
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setTitle("PDF Info title")
    c.setAuthor("Han JP, Kim A")
    c.setCreator("Evidica")
    c.drawString(72, 720, "DOI: 10.1234/example.2026.7")
    c.drawString(72, 700, "PMID: 12345678")
    c.save()
    metadata = extract_pdf_metadata(path)
    assert metadata["title"] == "PDF Info title"
    assert metadata["authors"] == "Han JP, Kim A"
    assert metadata["doi"] == "10.1234/example.2026.7"
    assert metadata["detected_pmid"] == "12345678"


def test_identifier_detection_is_limited_to_first_two_pages(tmp_path):
    path = tmp_path / "late-identifiers.pdf"
    c = canvas.Canvas(str(path), pagesize=letter)
    c.drawString(72, 720, "Opening page without identifiers")
    c.showPage()
    c.drawString(72, 720, "Second page without identifiers")
    c.showPage()
    c.drawString(72, 720, "DOI: 10.9999/too.late")
    c.drawString(72, 700, "PMID: 99887766")
    c.save()
    metadata = extract_pdf_metadata(path)
    assert metadata["doi"] is None and metadata["detected_pmid"] is None


def test_direct_evidence_is_generic_and_library_clear_preserves_it(tmp_path):
    idx = EvidenceIndex(tmp_path / "index.db")
    pdf = tmp_path / "source.pdf"
    pdf.write_bytes(b"%PDF-1.4\n" + b"x" * 2200)
    direct_id = direct_source_id("c" * 64)
    passage = _passage(
        "Ring annuloplasty reduced recurrent tricuspid regurgitation after repair.")
    idx.replace(direct_id, pdf, [passage], 1)
    idx.replace("library-1", pdf, [passage], 1)
    lookup = {
        direct_id: {"pmid": direct_id, "source_id": direct_id,
                    "source_kind": "direct", "title": "Direct source"},
        "library-1": {"pmid": "library-1", "title": "Library source"},
    }
    results = idx.search("recurrent regurgitation ring annuloplasty", lookup, limit=8)
    direct = next(item for item in results if item["source_id"] == direct_id)
    assert direct["source_kind"] == "direct" and direct["pmid"] is None
    library = next(item for item in results if item["source_id"] == "library-1")
    assert library["source_kind"] == "library" and library["pmid"] == "library-1"

    idx.clear_library()
    assert idx.document(direct_id) is not None
    assert idx.document("library-1") is None


@pytest.mark.parametrize("use_fts", [True, False])
def test_hidden_passages_cannot_crow_active_source_out_of_candidates(tmp_path,
                                                                    use_fts):
    idx = EvidenceIndex(tmp_path / f"index-{use_fts}.db")
    if use_fts and not idx.fts_available:
        pytest.skip("SQLite FTS5 is unavailable")
    idx.fts_available = use_fts
    pdf = tmp_path / "source.pdf"
    pdf.write_bytes(b"%PDF-1.4\n" + b"x" * 2200)
    matching = _passage(
        "Ring annuloplasty reduced recurrent tricuspid regurgitation after repair.")
    # More hidden matches than search()'s minimum global candidate limit.
    for number in range(130):
        idx.replace(f"archived-{number:03d}", pdf, [matching], 1)
    idx.replace("active-source", pdf, [matching], 1)

    results = idx.search(
        "recurrent regurgitation after ring annuloplasty",
        {"active-source": {"pmid": "active-source", "title": "Active source"}},
        limit=1,
    )
    assert len(results) == 1 and results[0]["source_id"] == "active-source"
