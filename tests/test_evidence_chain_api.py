"""Evidence Chain v1.2 API contract and atomic citation workflow."""
from io import BytesIO
import json
from pathlib import Path
import zipfile

from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from evidica.models import Paper
from evidica.web.app import EVIDENCE_FILE_HASH_CACHE, app, pipe

client = TestClient(app)


def _pdf_bytes():
    buf = BytesIO()
    page = canvas.Canvas(buf, pagesize=letter)
    page.setFont("Helvetica-Bold", 14)
    page.drawString(72, 740, "RESULTS")
    page.setFont("Helvetica", 11)
    page.drawString(72, 710, "Frozen passages support a claim with exact source context.")
    page.drawString(72, 692, "Human reviewers classify the evidence before approval.")
    page.showPage()
    page.setFont("Helvetica-Bold", 14)
    page.drawString(72, 740, "DISCUSSION")
    page.setFont("Helvetica", 11)
    page.drawString(72, 710, "The audit trail preserves human decisions and source context.")
    page.drawString(72, 692, "Managed citations remain linked to frozen evidence snapshots.")
    page.save()
    return buf.getvalue()


def test_group_search_attach_review_verify_and_export():
    draft = client.get("/api/manuscript").json()
    claim = "This clinical claim is supported by a frozen exact source passage."
    saved = client.put("/api/manuscript", json={
        "title": "Evidence Chain API", "body": claim,
        "citation_style": "apa", "revision": draft["revision"],
    }).json()
    created = client.post("/api/manuscript/evidence-groups", json={
        "start": 0, "end": len(claim), "revision": saved["revision"],
        "label": "Primary clinical claim",
    })
    assert created.status_code == 200, created.text
    group_id = created.json()["group"]["id"]

    paper_id = "chain-api-paper"
    pipe.db.upsert_paper(Paper(
        pmid=paper_id, title="Frozen source context", authors="Han JP",
        journal="Evidence Systems", year=2026,
        abstract="Frozen passages and source context support claims"))
    uploaded = client.post(
        f"/api/papers/{paper_id}/pdf", content=_pdf_bytes(),
        headers={"content-type": "application/pdf",
                 "x-evidica-filename": "chain-source.pdf"},
    )
    assert uploaded.status_code == 200 and uploaded.json()["index_status"] == "ready"

    searched = client.post(f"/api/manuscript/evidence-groups/{group_id}/search", json={
        "query": "frozen exact source passage context", "limit": 8,
        "revision": saved["revision"],
    })
    assert searched.status_code == 200, searched.text
    result = next(item for item in searched.json()["results"]
                  if item["source_id"] == paper_id)
    attached = client.post(f"/api/manuscript/evidence-groups/{group_id}/evidence", json={
        "search_run_id": searched.json()["id"], "source_id": paper_id,
        "passage_id": result["id"], "evidence_role": "Direct support",
        "note": "Verified locally", "revision": saved["revision"],
    })
    assert attached.status_code == 200, attached.text
    payload = attached.json()
    assert payload["group"]["evidence"][0]["source_status"] == "current"
    assert payload["group"]["citation_text"] in payload["manuscript"]["body"]
    assert payload["manuscript"]["revision"] == saved["revision"] + 1

    reviewed = client.post(f"/api/manuscript/evidence-groups/{group_id}/review", json={
        "revision": payload["manuscript"]["revision"],
    })
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["group"]["status"] == "reviewed"

    verified = client.get("/api/manuscript/evidence-chain/verify")
    assert verified.status_code == 200 and verified.json()["valid"] is True
    exported = client.get("/api/manuscript/evidence-chain/export")
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("application/zip")
    with zipfile.ZipFile(BytesIO(exported.content)) as archive:
        assert "evidence-chain.pdf" in archive.namelist()
        assert "manifest.sha256" in archive.namelist()
        data = json.loads(archive.read("evidence-chain.json"))
    assert data["generator"]["name"] == "Evidica"
    assert searched.json()["id"] in [run["id"] for run in data["search_runs"]]
    assert "results_json" not in data["search_runs"][0]
    assert all(json.loads(event["event_json"]) == event["event"] for event in data["events"])


def test_revision_conflict_and_manual_citation_repair_contract():
    listing = client.get("/api/manuscript/evidence-groups").json()["groups"]
    group = next(item for item in listing if item["label"] == "Primary clinical claim")
    draft = client.get("/api/manuscript").json()
    stale = client.patch(f"/api/manuscript/evidence-groups/{group['id']}", json={
        "revision": draft["revision"] - 1, "label": "Stale edit",
    })
    assert stale.status_code == 409 and stale.json()["error"] == "revision_conflict"

    citation = group["citation_text"]
    manual = " [manually edited citation]"
    body = draft["body"].replace(citation, manual)
    edited = client.put("/api/manuscript", json={
        "title": draft["title"], "body": body,
        "citation_style": draft["citation_style"], "revision": draft["revision"],
    }).json()
    locked = client.get(f"/api/manuscript/evidence-groups/{group['id']}").json()["group"]
    assert locked["citation_status"] == "sync_needed"
    link_id = locked["evidence"][0]["id"]
    blocked = client.patch(
        f"/api/manuscript/evidence-groups/{group['id']}/evidence/{link_id}",
        json={"revision": edited["revision"], "note": "must not overwrite"})
    assert blocked.status_code == 409

    start = body.index(manual)
    repaired = client.post(
        f"/api/manuscript/evidence-groups/{group['id']}/citation/repair", json={
            "start": start, "end": start + len(manual),
            "revision": edited["revision"],
        })
    assert repaired.status_code == 200, repaired.text
    assert repaired.json()["group"]["citation_status"] == "normal"



def test_evidence_chain_ui_contract_is_present():
    html = client.get("/").text
    for marker in (
        'id="createEvidenceGroup"', 'id="evidenceGroupList"',
        'id="chainTab"', 'id="findTab"', 'id="setEvidenceActor"',
        'id="setEvidenceRole"', 'Export audit', 'Attach & cite',
    ):
        assert marker in html



def test_external_pdf_change_is_reported_and_blocks_review():
    group = next(item for item in client.get(
        "/api/manuscript/evidence-groups").json()["groups"]
        if item["label"] == "Primary clinical claim")
    paper = pipe.db.get("chain-api-paper")
    path = Path(paper["pdf_path"])
    original = path.read_bytes()
    try:
        path.write_bytes(original + b"\n% external drift")
        EVIDENCE_FILE_HASH_CACHE.clear()
        changed = client.get(
            f"/api/manuscript/evidence-groups/{group['id']}").json()["group"]
        assert changed["evidence"][0]["source_status"] == "changed"
        reviewed = client.post(
            f"/api/manuscript/evidence-groups/{group['id']}/review",
            json={"revision": client.get('/api/manuscript').json()["revision"]})
        assert reviewed.status_code == 409
        assert "source_file_changed" in reviewed.json()["error"]
    finally:
        path.write_bytes(original)
        EVIDENCE_FILE_HASH_CACHE.clear()


def test_export_audit_opens_save_dialog_in_work_folder(tmp_path, monkeypatch):
    import evidica.web.app as appmod
    seen = {}

    def fake_dialog(default, default_dir=None):
        seen.update(default=default, default_dir=default_dir)
        return str(tmp_path / "C1 audit")                      # no suffix: .zip is added

    monkeypatch.setattr(appmod, "_choose_save_path", fake_dialog)
    saved = client.post("/api/manuscript/evidence-chain/export").json()
    assert seen["default"].startswith("evidence-chain_") and seen["default"].endswith(".zip")
    assert seen["default_dir"] == appmod.WORK_DIR / "evidence_chain"   # the dialog helper creates it
    assert saved["path"] == str(tmp_path / "C1 audit.zip") and saved["groups"] >= 1
    with zipfile.ZipFile(saved["path"]) as archive:
        assert "evidence-chain.pdf" in archive.namelist()
        assert "manifest.sha256" in archive.namelist()
    monkeypatch.setattr(appmod, "_choose_save_path", lambda default, default_dir=None: None)
    assert client.post("/api/manuscript/evidence-chain/export").json() == {"cancelled": True}
