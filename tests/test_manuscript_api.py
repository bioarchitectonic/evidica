"""End-to-end local API checks for manual PDF → evidence → citation."""
from io import BytesIO

from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from evidica.models import Paper
from evidica.web.app import app, evidence_index, manuscripts, pipe


client = TestClient(app)


def _pdf_bytes():
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, 740, "RESULTS")
    c.setFont("Helvetica", 11)
    c.drawString(72, 710, "Ring annuloplasty reduced recurrent tricuspid regurgitation.")
    c.drawString(72, 692, "The repair group had improved five-year survival.")
    c.showPage()
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, 740, "DISCUSSION")
    c.setFont("Helvetica", 11)
    c.drawString(72, 710, "These findings support careful longitudinal follow-up.")
    c.showPage()
    c.save()
    return buf.getvalue()


def test_manuscript_autosave_revision_contract():
    draft = client.get("/api/manuscript").json()
    saved = client.put("/api/manuscript", json={
        "title": "Clinical draft", "body": "The author wrote this sentence.",
        "citation_style": "apa", "revision": draft["revision"],
    })
    assert saved.status_code == 200 and saved.json()["body"].startswith("The author")
    conflict = client.put("/api/manuscript", json={
        "title": "Stale", "body": "stale", "revision": draft["revision"],
    })
    assert conflict.status_code == 409 and conflict.json()["error"] == "revision_conflict"


def test_manual_pdf_to_highlighted_evidence_and_citation():
    pmid = "evidence-route-1"
    pipe.db.upsert_paper(Paper(
        pmid=pmid, title="Tricuspid repair outcomes", authors="Wang TKM, Griffin BP",
        journal="J Surg", year=2021, abstract="Annuloplasty and regurgitation outcomes"))
    upload = client.post(
        f"/api/papers/{pmid}/pdf", content=_pdf_bytes(),
        headers={"content-type": "application/pdf", "x-evidica-filename": "paper.pdf"},
    )
    assert upload.status_code == 200, upload.text
    assert upload.json()["index_status"] == "ready"
    assert pipe.db.get(pmid)["pdf_source"] == "manual"

    found = client.post("/api/manuscript/evidence", json={
        "text": "Recurrent tricuspid regurgitation was reduced after ring annuloplasty.",
        "limit": 5,
    })
    assert found.status_code == 200, found.text
    result = next(r for r in found.json()["results"] if r["pmid"] == pmid)
    assert result["page"] == 1 and result["section"] == "Results"
    assert result["boxes"] and "annuloplasty" in result["text"].lower()

    page = client.get(f"/api/pdf/{pmid}/page/1.png")
    assert page.status_code == 200 and page.content.startswith(b"\x89PNG")

    inserted = client.post(f"/api/manuscript/citations/{pmid}",
                           json={"passage_id": result["id"]})
    assert inserted.status_code == 200
    assert inserted.json()["inline"] == "(Wang & Griffin, 2021)"
    assert inserted.json()["references"]


def test_manual_pdf_rejects_unknown_paper_and_non_pdf():
    assert client.post("/api/papers/not-here/pdf", content=_pdf_bytes()).status_code == 404
    pmid = "bad-pdf-route"
    pipe.db.upsert_paper(Paper(pmid=pmid, title="Bad PDF"))
    bad = client.post(f"/api/papers/{pmid}/pdf", content=b"<html>blocked</html>")
    assert bad.status_code == 400


def test_library_reset_preserves_draft_but_clears_derived_evidence():
    draft = client.get("/api/manuscript").json()
    saved = client.put("/api/manuscript", json={
        "title": "Reset-safe draft", "body": "This draft must survive a Library reset.",
        "citation_style": "apa", "revision": draft["revision"],
    })
    assert saved.status_code == 200

    pmid = "reset-safety-route"
    pipe.db.upsert_paper(Paper(pmid=pmid, title="Temporary indexed source"))
    attached = client.post(
        f"/api/papers/{pmid}/pdf", content=_pdf_bytes(),
        headers={"content-type": "application/pdf", "x-evidica-filename": "source.pdf"},
    )
    assert attached.status_code == 200 and evidence_index.document(pmid)

    cleared = client.post("/api/library/clear")
    assert cleared.status_code == 200
    assert client.get("/api/manuscript").json()["body"] == saved.json()["body"]
    assert evidence_index.document(pmid) is None
