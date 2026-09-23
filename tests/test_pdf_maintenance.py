"""PDF maintenance endpoints: path repair and bulk indexing (v1.2.2)."""
import time

from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from evidica.config import PDF_DIR
from evidica.models import Paper, PdfStatus
from evidica.web.app import app, evidence_index, pipe

client = TestClient(app)


def _wipe():
    with pipe.db.conn() as c:
        c.execute("DELETE FROM papers")


def _fixture_pdf(path):
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, 740, "RESULTS")
    c.setFont("Helvetica", 11)
    c.drawString(72, 710, "Bulk indexing made every downloaded PDF searchable.")
    c.showPage()
    c.save()
    return path


def _paper(pmid, pdf_path=None, status=PdfStatus.DOWNLOADED.value):
    pipe.db.upsert_paper(Paper(pmid=pmid, title=f"Paper {pmid}", authors="Han J",
                               journal="J", year=2026, stream="s1"))
    pipe.db.update(pmid, pdf_status=status,
                   pdf_path=str(pdf_path) if pdf_path else None,
                   pdf_source="unpaywall" if pdf_path else None)


def test_repair_preview_then_apply(tmp_path):
    _wipe()
    foreign = _fixture_pdf(tmp_path / "700001.pdf")          # lives outside pdfs/
    _paper("700001", foreign)
    _paper("700002", tmp_path / "gone.pdf")                  # file vanished
    local = _fixture_pdf(PDF_DIR / "700003.pdf")             # already home
    _paper("700003", local)

    preview = client.post("/api/pdfs/repair", json={"apply": False}).json()
    assert (preview["to_copy"], preview["missing"], preview["local_ok"]) == (1, 1, 1)
    assert pipe.db.get("700001")["pdf_path"] == str(foreign)  # preview changed nothing

    result = client.post("/api/pdfs/repair", json={"apply": True}).json()
    assert result["copied"] == 1 and result["errors"] == 0

    moved = pipe.db.get("700001")
    assert moved["pdf_path"] == str(PDF_DIR / "700001.pdf")
    assert (PDF_DIR / "700001.pdf").is_file()
    assert foreign.is_file()                                  # original left in place
    gone = pipe.db.get("700002")
    assert gone["pdf_status"] == PdfStatus.MANUAL_NEEDED.value
    assert not gone["pdf_path"]
    assert pipe.db.get("700003")["pdf_path"] == str(local)    # untouched

    again = client.post("/api/pdfs/repair", json={"apply": False}).json()
    assert again["to_copy"] == 0 and again["missing"] == 0


def _wait_for_job(job_id, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job.get("finished"):
            return job
        time.sleep(0.05)
    raise AssertionError("index job did not finish in time")


def test_index_all_indexes_then_skips_unchanged(tmp_path):
    _wipe()
    evidence_index.clear()
    pdf = _fixture_pdf(PDF_DIR / "700010.pdf")
    _paper("700010", pdf)
    _paper("700011")                                          # no PDF -> not a target

    started = client.post("/api/index/all").json()
    assert started["total"] == 1
    job = _wait_for_job(started["job_id"])
    assert job["indexed"] == 1 and job["failed"] == 0

    document = evidence_index.document("700010")
    assert document["status"] == "ready" and document["passage_count"] > 0

    rerun = client.post("/api/index/all").json()
    assert rerun["total"] == 0                                # unchanged -> skipped
