"""Export (drop untriaged, .md-by-stream zip / .csv), query provenance,
round-trip, and the per-paper stream setter."""
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

import evidica.web.app as appmod
from evidica.web.app import app
from evidica.db import Database
from evidica.models import Paper
from evidica.stages.export import ExportStage
from evidica.stages.ingest import IngestStage
from evidica import settings

client = TestClient(app)


@pytest.fixture(autouse=True)
def _streams():
    settings.save({"search_streams": [
        {"id": "s2", "label": "Surgery", "color": "#3366cc"},
        {"id": "s3a", "label": "Anatomy", "color": "#cc3366"}]})
    yield
    settings.save({"search_streams": []})


def _seed(db):
    db.upsert_paper(Paper(pmid="12345678", title="Cone repair review.",
                          authors="Deng MX, Honjo O", journal="Int J Cardiol",
                          year=2026, doi="10.1/x",
                          abstract="The cone reconstruction is the prevailing strategy.",
                          triage_tag="core", stream="s2",
                          raw={"queries": ["Ebstein anomaly repair"]}))
    db.upsert_paper(Paper(pmid="23456789", title="Septal displacement cutoff.",
                          journal="Ann Pediatr Cardiol", year=2024,
                          triage_tag="maybe", stream="s3a",
                          raw={"queries": ["tricuspid displacement"]}))
    db.upsert_paper(Paper(pmid="34567890", title="Triaged no-stream paper.",
                          year=2020, triage_tag="keep"))        # -> unsorted.md
    db.upsert_paper(Paper(pmid="45678901", title="Untriaged paper.",
                          stream="s2"))                          # NO triage -> dropped


def _db(tmp_path, name="t.db"):
    db = Database(path=str(tmp_path / name)); db.init(); return db


# ---- drop untriaged + grouping ----------------------------------------
def test_csv_includes_all_with_citation(tmp_path):
    db = _db(tmp_path); _seed(db)
    text = ExportStage(db).to_csv(db.list())
    assert "Ebstein anomaly repair" in text
    assert "Untriaged paper" in text and "45678901" in text    # CSV keeps everything
    assert "citation" in text.splitlines()[0]                  # citation column present
    assert "(2020)" in text                                    # APA citation rendered


def test_markdown_by_stream_drops_untriaged(tmp_path):
    db = _db(tmp_path); _seed(db)
    files = ExportStage(db).to_markdown(db.list())
    # filenames carry the (slugged, lowercased) label; H1 keeps the real label
    assert set(files) == {"s2_surgery.md", "s3a_anatomy.md", "unsorted.md"}
    assert files["s2_surgery.md"].startswith("# Surgery")
    assert "## [1] Cone repair review. #core #s2" in files["s2_surgery.md"]
    assert "- **Query:** Ebstein anomaly repair" in files["s2_surgery.md"]
    assert "45678901" not in files["s2_surgery.md"]            # untriaged dropped
    assert "Triaged no-stream paper." in files["unsorted.md"]


def test_markdown_filename_slugs_label_and_plain_when_id(tmp_path):
    settings.save({"search_streams": [
        {"id": "s2", "label": "Surgical correction", "color": "#3366cc"},
        {"id": "sx", "label": "sx", "color": "#445566"}]})
    db = _db(tmp_path)
    db.upsert_paper(Paper(pmid="66666666", title="P", triage_tag="core", stream="s2"))
    db.upsert_paper(Paper(pmid="55555555", title="Q", triage_tag="keep", stream="sx"))
    files = ExportStage(db).to_markdown(db.list())
    assert "s2_surgical_correction.md" in files               # spaces/case -> _ , lower
    assert "sx.md" in files                                    # label == id -> no suffix
    assert files["s2_surgical_correction.md"].startswith("# Surgical correction")


def test_roundtrip_export_then_import(tmp_path):
    db = _db(tmp_path, "a.db"); _seed(db)
    files = ExportStage(db).to_markdown(db.list())
    vault = tmp_path / "vault"; vault.mkdir()
    for name, content in files.items():
        (vault / name).write_text(content, encoding="utf-8")

    db2 = _db(tmp_path, "b.db")
    r = IngestStage(db2).run(vault=str(vault))
    assert r["imported"] == 3                                   # 3 triaged (1 dropped)
    p = db2.get("12345678")
    assert p["title"] == "Cone repair review." and p["authors"] == "Deng MX, Honjo O"
    assert p["journal"] == "Int J Cardiol" and p["year"] == 2026 and p["doi"] == "10.1/x"
    assert p["triage_tag"] == "core" and p["stream"] == "s2"
    assert json.loads(p["raw"])["queries"] == ["Ebstein anomaly repair"]
    assert p["abstract"].startswith("The cone reconstruction")


def test_import_captures_file_query_header(tmp_path):
    db = _db(tmp_path)
    v = tmp_path / "vault"; v.mkdir()
    (v / "q.md").write_text(
        '# topic\n\n**Query:** `("Ebstein"[tiab])`\n\n---\n\n'
        "## [1] A paper. #core #s2\n- **PMID:** [12345678](u)\n", encoding="utf-8")
    IngestStage(db).run(vault=str(v))
    assert json.loads(db.get("12345678")["raw"])["queries"] == ['("Ebstein"[tiab])']


# ---- endpoint: native Save dialog, md -> zip, csv ---------------------
def test_export_endpoint_md_zip(tmp_path, monkeypatch):
    appmod.pipe.db.upsert_paper(Paper(pmid="91234567", title="Endpoint paper.",
                                      triage_tag="core", stream="s2"))
    target = tmp_path / "my review.zip"
    monkeypatch.setattr(appmod, "_choose_save_path", lambda default="x", default_dir=None: str(target))
    r = client.post("/api/export?format=md&triage=core&stream=s2").json()
    assert r["path"].endswith("my review.zip")
    assert "s2_surgery.md" in r["inside"] and "README.md" in r["inside"]
    with zipfile.ZipFile(target) as z:
        assert "s2_surgery.md" in z.namelist() and "README.md" in z.namelist()
        assert "91234567" in z.read("s2_surgery.md").decode("utf-8")
        assert "grouped by stream" in z.read("README.md").decode("utf-8")


def test_export_endpoint_csv(tmp_path, monkeypatch):
    appmod.pipe.db.upsert_paper(Paper(pmid="92345678", title="Csv paper.",
                                      triage_tag="keep", stream="s2"))
    target = tmp_path / "sheet.csv"
    monkeypatch.setattr(appmod, "_choose_save_path", lambda default="x", default_dir=None: str(target))
    r = client.post("/api/export?format=csv&triage=keep&stream=s2").json()
    assert r["path"].endswith("sheet.csv") and target.exists()


def test_export_endpoint_enforces_extension(tmp_path, monkeypatch):
    appmod.pipe.db.upsert_paper(Paper(pmid="92000001", title="x",
                                      triage_tag="core", stream="s2"))
    monkeypatch.setattr(appmod, "_choose_save_path",
                        lambda default="x", default_dir=None: str(tmp_path / "noext"))
    r = client.post("/api/export?format=md&triage=core&stream=s2").json()
    assert r["path"].endswith(".zip") and (tmp_path / "noext.zip").exists()


def test_export_endpoint_no_triaged_papers(monkeypatch):
    monkeypatch.setattr(appmod, "_choose_save_path", lambda default="x", default_dir=None: "/tmp/x.zip")
    r = client.post("/api/export?format=md&search=__no_such_paper_zzz__").json()
    assert "error" in r


def test_export_endpoint_cancelled(monkeypatch):
    appmod.pipe.db.upsert_paper(Paper(pmid="90000001", title="x",
                                      triage_tag="core", stream="s2"))
    monkeypatch.setattr(appmod, "_choose_save_path", lambda default="x", default_dir=None: None)
    assert client.post("/api/export?format=md&triage=core").json() == {"cancelled": True}


# ---- citation: endpoint + cite export + all-paper csv ----------------
def test_citation_endpoint():
    appmod.pipe.db.upsert_paper(Paper(pmid="91111111", title="Cone repair.",
                                      authors="Deng MX, Honjo O", journal="J Card",
                                      year=2026, doi="10.1/cone", triage_tag="core"))
    r = client.get("/api/citation/91111111?style=mla").json()
    assert r["style"] == "mla" and "Deng" in r["citation"]
    assert client.get("/api/citation/91111111?style=bogus").json()["style"] == "apa"


def test_citation_endpoint_unknown_pmid():
    assert client.get("/api/citation/00000000").status_code == 404


def test_export_citations_bundle_drops_untagged(tmp_path, monkeypatch):
    appmod.pipe.db.upsert_paper(Paper(pmid="91222333", title="Tagged.",
                                      authors="Lee J", year=2020, triage_tag="core", stream="s2"))
    appmod.pipe.db.upsert_paper(Paper(pmid="91222334", title="Untagged.",
                                      authors="Kim S", year=2019, stream="s2"))
    target = tmp_path / "myrefs.zip"
    monkeypatch.setattr(appmod, "_choose_save_path", lambda default="x", default_dir=None: str(target))
    r = client.post("/api/export-citations",
                    json={"pmids": ["91222333", "91222334"], "style": "apa"}).json()
    assert sorted(r["inside"]) == ["myrefs.csv", "myrefs.md"]   # md + csv, named like the zip
    assert r["count"] == 1                                       # untagged dropped
    with zipfile.ZipFile(target) as z:
        assert set(z.namelist()) == {"myrefs.md", "myrefs.csv"}
        md = z.read("myrefs.md").decode("utf-8")
        assert "References — APA" in md
        assert "Lee" in md and "Kim" not in md                  # only the tagged paper
        csv_text = z.read("myrefs.csv").decode("utf-8")
        assert csv_text.splitlines()[0] == "stream,paper_id,pmid,doi,citation"
        assert "Lee" in csv_text


def test_export_citations_style_flows_to_md(tmp_path, monkeypatch):
    appmod.pipe.db.upsert_paper(Paper(pmid="91222999", title="Styled.",
                                      authors="Wang TKM", year=2022, triage_tag="keep", stream="s2"))
    target = tmp_path / "evidica_citations.zip"
    monkeypatch.setattr(appmod, "_choose_save_path", lambda default="x", default_dir=None: str(target))
    client.post("/api/export-citations", json={"pmids": ["91222999"], "style": "chicago"})
    with zipfile.ZipFile(target) as z:
        assert "References — Chicago" in z.read("evidica_citations.md").decode("utf-8")


def test_export_citations_nothing_to_export(monkeypatch):
    appmod.pipe.db.upsert_paper(Paper(pmid="91777777", title="Untagged only.", authors="No T"))
    monkeypatch.setattr(appmod, "_choose_save_path", lambda default="x", default_dir=None: "/tmp/x.zip")
    r = client.post("/api/export-citations", json={"pmids": ["91777777"]}).json()
    assert "error" in r and "tag papers" in r["error"]            # 1st pass: needs a triage tag


def test_export_citations_drops_no_stream(monkeypatch):
    appmod.pipe.db.upsert_paper(Paper(pmid="91666666", title="Tagged, no stream.",
                                      authors="Han J", year=2023, triage_tag="core"))  # no stream
    monkeypatch.setattr(appmod, "_choose_save_path", lambda default="x", default_dir=None: "/tmp/x.zip")
    r = client.post("/api/export-citations", json={"pmids": ["91666666"]}).json()
    assert "error" in r and "stream" in r["error"].lower()        # 2nd pass: needs a stream


def test_export_citations_cancelled(monkeypatch):
    appmod.pipe.db.upsert_paper(Paper(pmid="91888888", title="C.", triage_tag="core", stream="s2"))
    monkeypatch.setattr(appmod, "_choose_save_path", lambda default="x", default_dir=None: None)
    assert client.post("/api/export-citations",
                       json={"pmids": ["91888888"]}).json() == {"cancelled": True}


def test_export_csv_includes_untriaged_and_citation(tmp_path, monkeypatch):
    appmod.pipe.db.upsert_paper(Paper(pmid="91333444", title="No tag here.",
                                      authors="Park H", year=2021))          # untriaged
    target = tmp_path / "all.csv"
    monkeypatch.setattr(appmod, "_choose_save_path", lambda default="x", default_dir=None: str(target))
    client.post("/api/export?format=csv&search=No tag here").json()
    text = target.read_text(encoding="utf-8")
    assert "citation" in text.splitlines()[0]         # citation column header
    assert "91333444" in text and "Park" in text      # untriaged present + APA rendered


# ---- per-paper stream setter ------------------------------------------
def test_set_stream_endpoint():
    appmod.pipe.db.upsert_paper(Paper(pmid="93456789", title="S", triage_tag="core"))
    assert client.post("/api/papers/93456789/stream?stream=s2").json()["stream"] == "s2"
    assert appmod.pipe.db.get("93456789")["stream"] == "s2"
    assert client.post("/api/papers/93456789/stream?stream=").json()["stream"] is None
    assert client.post("/api/papers/93456789/stream?stream=nope").status_code == 400
    assert client.post("/api/papers/00000000/stream?stream=s2").status_code == 404


def test_export_citations_bibtex_keys_unique(tmp_path, monkeypatch):
    for pmid, title in (("91444001", "First."), ("91444002", "Second."), ("91444003", "Third.")):
        appmod.pipe.db.upsert_paper(Paper(pmid=pmid, title=title, authors="Lee J",
                                          year=2020, triage_tag="core", stream="s2"))
    target = tmp_path / "refs.zip"
    monkeypatch.setattr(appmod, "_choose_save_path", lambda default="x", default_dir=None: str(target))
    r = client.post("/api/export-citations",
                    json={"pmids": ["91444001", "91444002", "91444003"], "style": "bibtex"}).json()
    assert r["inside"] == ["refs.bib", "refs.csv"]
    with zipfile.ZipFile(target) as z:
        bib = z.read("refs.bib").decode("utf-8")
        csv_text = z.read("refs.csv").decode("utf-8")
    keys = [line.split("{", 1)[1].rstrip(",") for line in bib.splitlines() if line.startswith("@")]
    assert keys == ["lee2020", "lee2020a", "lee2020b"]
    assert "lee2020a" in csv_text and "lee2020b" in csv_text   # CSV carries the same keys


def test_export_pdf_holds_the_markdown_papers(tmp_path, monkeypatch):
    import pdfplumber
    appmod.pipe.db.upsert_paper(Paper(pmid="91555001", title="손 위생 감사 PDFX.", authors="Kim S",
                                      year=2024, triage_tag="core", stream="s2"))
    appmod.pipe.db.upsert_paper(Paper(pmid="91555002", title="Untagged PDFX.", authors="Lee J",
                                      year=2024, stream="s2"))
    target = tmp_path / "lib.pdf"
    monkeypatch.setattr(appmod, "_choose_save_path", lambda default="x", default_dir=None: str(target))
    r = client.post("/api/export?format=pdf&search=PDFX").json()
    assert r["count"] == 1 and target.read_bytes().startswith(b"%PDF")
    with pdfplumber.open(target) as pdf:
        text = "\n".join(page.extract_text() or "" for page in pdf.pages)
    assert "손 위생 감사" in text and "Untagged" not in text   # same selection as .md
