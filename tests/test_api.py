"""Route-level smoke tests via FastAPI TestClient (uses the temp DB)."""
from fastapi.testclient import TestClient
from evidica import __version__
from evidica.web.app import app, pipe
from evidica.models import Paper

client = TestClient(app)

def _wipe():
    with pipe.db.conn() as c:
        c.execute("DELETE FROM papers")

EXPECTED_HEADER = ("paper_id,pmid,pmcid,doi,openalex_id,europepmc_id,"
                   "sources,run_ids,title,authors,journal,year,stream,"
                   "triage_tag,pdf_status,pdf_source,pdf_path,abstract")

def test_papers_endpoint():
    _wipe()
    pipe.db.upsert_paper(Paper(pmid="111", title="Heart study", authors="Han J",
                               journal="Cardio", year=2022, doi="10.1/x", stream="s1"))
    pipe.db.update("111", triage_tag="core")
    r = client.get("/api/papers")
    assert r.status_code == 200
    assert "111" in [p["pmid"] for p in r.json()]

def test_export_csv_header_and_rows():
    _wipe()
    pipe.db.upsert_paper(Paper(pmid="222", title="Valve repair", authors="Kim A",
                               journal="J Surg", year=2021, doi="10.2/y", stream="s2"))
    r = client.get("/api/export.csv")
    assert r.status_code == 200
    assert "text/csv" in r.headers["content-type"]
    lines = r.text.splitlines()
    assert lines[0] == EXPECTED_HEADER
    assert any("222" in ln and "Valve repair" in ln for ln in lines[1:])

def test_triage_roundtrip():
    _wipe()
    pipe.db.upsert_paper(Paper(pmid="333", title="X"))
    r = client.post("/api/papers/333/triage?tag=keep")
    assert r.status_code == 200
    assert pipe.db.get("333")["triage_tag"] == "keep"

def test_triage_rejects_invalid_tag():
    _wipe()
    pipe.db.upsert_paper(Paper(pmid="444", title="Y"))
    r = client.post("/api/papers/444/triage?tag=bogus")
    assert r.status_code == 400
    assert pipe.db.get("444")["triage_tag"] is None   # nothing written

def test_triage_unknown_pmid():
    _wipe()
    r = client.post("/api/papers/999/triage?tag=core")
    assert r.status_code == 404

def test_clear_empties_library_and_sets_no_store():
    _wipe()
    pipe.db.upsert_paper(Paper(pmid="1"))
    pipe.db.upsert_paper(Paper(pmid="2"))
    r = client.post("/api/library/clear")
    assert r.status_code == 200
    assert r.headers.get("cache-control") == "no-store"      # browser can't cache
    assert client.get("/api/papers").json() == []            # actually empty
    assert client.get("/api/stats").json()["total"] == 0

def test_clear_also_clears_streams():
    client.post("/api/settings",
                json={"search_streams": [{"id": "s1", "label": "X", "color": "#4f7d5d"}]})
    assert client.get("/api/settings").json()["search_streams"]      # present first
    client.post("/api/library/clear")
    assert client.get("/api/settings").json()["search_streams"] == []  # cleared


def test_settings_accepts_search_engine():
    # the Settings model must accept search_engine, else the UI toggle silently
    # never persists (regression guard for that wiring).
    client.post("/api/settings", json={"search_engine": "openalex"})
    assert client.get("/api/settings").json()["search_engine"] == "openalex"
    client.post("/api/settings", json={"search_engine": "pubmed"})
    assert client.get("/api/settings").json()["search_engine"] == "pubmed"


def test_stats_methods_and_detection_endpoints():
    _wipe()
    pipe.db.upsert_paper(Paper(pmid="900", title="A random-effects meta-analysis",
                               abstract="Pooled odds ratio; I2=60%; Egger's test."))
    pipe.db.upsert_paper(Paper(pmid="901", title="Qualitative themes", abstract="No stats."))
    methods = client.get("/api/stats-methods").json()["methods"]
    assert len(methods) >= 30 and client.get("/api/stats-methods/i2").status_code == 200
    assert client.get("/api/stats-methods/nope").status_code == 404
    # v1.2.2: detection is served per paper, fetched when an abstract expands
    got = {m["id"] for m in
           client.get("/api/papers/900/stats-methods").json()["stats_methods"]}
    assert {"random-effects", "odds-ratio", "i2", "eggers-test"} <= got
    assert client.get("/api/papers/901/stats-methods").json()["stats_methods"] == []
    assert client.get("/api/papers/nope/stats-methods").status_code == 404
    # /api/papers stays untouched (no per-row detection cost on Library/Citation)
    assert "stats_methods" not in client.get("/api/papers").json()[0]

def test_page_footer_shows_the_package_version():
    assert f">Evidica v{__version__} · " in client.get("/").text

def test_ui_fonts_are_bundled():
    html = client.get("/").text
    assert "fonts.googleapis.com" not in html and "fonts.gstatic.com" not in html
    for name in ("SourceSerif4-Variable.ttf", "Inter-Variable.ttf",
                 "IBMPlexMono-Regular.ttf", "IBMPlexMono-Medium.ttf"):
        assert f"/fonts/{name}" in html
        r = client.get(f"/fonts/{name}")
        assert r.status_code == 200 and r.content[:4] == b"\x00\x01\x00\x00"
