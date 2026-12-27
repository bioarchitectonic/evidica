#!/usr/bin/env python3
"""Generate the fully synthetic Evidence Chain demo package.

EVERYTHING in this demo is FABRICATED: paper titles, authors, journals,
identifiers (PMID 9000xxxx / DOI 10.5555/synth.*), PDF contents, the
manuscript text, and the reviewer name ("A. Researcher"). No real project
data is read, and your real `evidica_work/` folder is never touched — each
run creates a throwaway work directory and deletes nothing else.

The script drives Evidica's REAL code paths end to end through the same HTTP
contract the app uses (FastAPI TestClient): library insert -> PDF upload +
passage indexing -> manuscript save -> Evidence Group creation from an exact
claim selection -> persisted BM25 passage search -> evidence attachment with
frozen snapshots + managed citations (one transaction) -> human review ->
claim drift (needs_review) -> tamper-evident audit verification -> export.
On the way a label is corrected, a role is set after attaching, a passage is
removed, a reworded claim is linked again and a hand-edited citation is
repaired, so the record holds all eight kinds of event.

Run from the Evidica app root (needs requirements.txt + requirements-dev.txt):

    python examples/evidence-chain-demo/make_mock_evidence_chain.py

Output: examples/evidence-chain-demo/out/
    evidence-chain-demo.zip     the real audit export (json / md / pdf / html / sha256)
    unpacked/                   the same five files, unzipped for reading
    demo-summary.json           what was created, with group states
"""
import json
import os
import sys
import tempfile
import zipfile
from io import BytesIO
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_ROOT = HERE.parent.parent
OUT = HERE / "out"

# Isolate BEFORE any evidica import — the whole point of the demo. If you
# pre-set EVIDICA_WORK_DIR (to an EMPTY folder), the demo builds there so you
# can afterwards open the same data in the app:
#   EVIDICA_WORK_DIR=/tmp/evidica_demo python3 examples/evidence-chain-demo/make_mock_evidence_chain.py
#   EVIDICA_WORK_DIR=/tmp/evidica_demo PYTHONPATH=src python3 -m evidica.cli serve
if "EVIDICA_WORK_DIR" not in os.environ:
    os.environ["EVIDICA_WORK_DIR"] = tempfile.mkdtemp(prefix="evidica_mock_")
WORK = Path(os.environ["EVIDICA_WORK_DIR"])
sys.path.insert(0, str(APP_ROOT / "src"))

from fastapi.testclient import TestClient          # noqa: E402
from reportlab.lib.pagesizes import letter          # noqa: E402
from reportlab.pdfgen import canvas                 # noqa: E402

from evidica import __version__                     # noqa: E402
from evidica.models import Paper                    # noqa: E402
from evidica.web.app import app, pipe               # noqa: E402

client = TestClient(app)

ACTOR = {"evidence_actor_name": "A. Researcher", "evidence_actor_role": "Author"}

# --------------------------------------------------------------------------
# Synthetic corpus — a neutral, obviously fabricated topic (hand hygiene
# adherence), unrelated to any real Evidica project.
# --------------------------------------------------------------------------
PAPERS = [
    {
        "pmid": "90000001", "doi": "10.5555/synth.0001", "year": 2024,
        "title": "Electronic monitoring of hand hygiene adherence in intensive care: "
                 "a cluster randomized trial (SYNTHETIC)",
        "authors": "Example A, Sample B, Placeholder C",
        "journal": "Journal of Synthetic Hospital Epidemiology",
        "abstract": "A fabricated cluster randomized trial of electronic monitoring "
                    "with unit-level feedback. Adherence rose from 61% to 78% "
                    "(odds ratio 2.1, 95% CI 1.6 to 2.8).",
        "pages": [
            ("METHODS", ["Twelve synthetic intensive care units were randomized to "
                         "electronic monitoring with unit-level feedback or usual care.",
                         "Hand hygiene opportunities were counted by badge sensors at "
                         "the room entry and exit."]),
            ("RESULTS", ["Electronic monitoring with unit-level feedback increased hand "
                         "hygiene adherence from 61 percent to 78 percent.",
                         "The adjusted odds ratio for adherence was 2.1 with a 95 percent "
                         "confidence interval from 1.6 to 2.8."]),
        ],
    },
    {
        "pmid": "90000002", "doi": "10.5555/synth.0002", "year": 2023,
        "title": "Alcohol-based rub placement at the point of care: an interrupted "
                 "time series (SYNTHETIC)",
        "authors": "Example D, Sample E",
        "journal": "Synthetic Infection Control Quarterly",
        "abstract": "A fabricated interrupted time series on dispenser placement. "
                    "Point-of-care placement produced an immediate level change in "
                    "adherence.",
        "pages": [
            ("RESULTS", ["Moving alcohol-based rub dispensers to the point of care "
                         "produced an immediate adherence level change of 9 percentage "
                         "points.",
                         "The slope of monthly adherence did not change after the "
                         "placement intervention."]),
        ],
    },
    {
        "pmid": "90000003", "doi": "10.5555/synth.0003", "year": 2022,
        "title": "Education-only programmes and hand hygiene adherence: a synthetic "
                 "systematic review and meta-analysis (SYNTHETIC)",
        "authors": "Example F, Sample G, Placeholder H",
        "journal": "Synthetic Review Archive",
        "abstract": "A fabricated random-effects meta-analysis of education-only "
                    "interventions. Pooled odds ratio 1.3 with high heterogeneity "
                    "(I2 = 74%). Effects decayed within six months in most trials.",
        "pages": [
            ("RESULTS", ["The pooled odds ratio for education-only programmes was 1.3 "
                         "with substantial heterogeneity, I2 of 74 percent.",
                         "Adherence gains from education alone decayed toward baseline "
                         "within six months in nine of eleven synthetic trials."]),
            ("DISCUSSION", ["Education-only interventions rarely sustained hand hygiene "
                            "adherence without an environmental or feedback component."]),
        ],
    },
    {
        "pmid": "90000004", "doi": "10.5555/synth.0004", "year": 2021,
        "title": "Observer effects in direct hand hygiene audits: quantifying the "
                 "Hawthorne effect (SYNTHETIC)",
        "authors": "Example I, Sample J",
        "journal": "Synthetic Methods in Epidemiology",
        "abstract": "A fabricated comparison of overt and covert observation. Overt "
                    "audits overestimated adherence by 17 percentage points.",
        "pages": [
            ("RESULTS", ["Overt direct observation audits overestimated hand hygiene "
                         "adherence by 17 percentage points compared with covert "
                         "observation."]),
            ("LIMITATIONS", ["The Hawthorne effect was largest during the first audit "
                             "week, and the synthetic comparison covered a single "
                             "setting only."]),
        ],
    },
    {
        "pmid": "90000005", "doi": "10.5555/synth.0005", "year": 2020,
        "title": "Defining the hand hygiene opportunity: the WHO five moments "
                 "framework in practice (SYNTHETIC)",
        "authors": "Example K",
        "journal": "Synthetic Guidelines Review",
        "abstract": "A fabricated definitional paper. An opportunity is any of the "
                    "five WHO moments requiring hand hygiene, counted once per moment.",
        "pages": [
            ("DEFINITIONS", ["A hand hygiene opportunity is defined as any single one of "
                             "the five WHO moments that requires hand hygiene, counted "
                             "once per moment per patient contact."]),
        ],
    },
    {
        "pmid": "90000006", "doi": "10.5555/synth.0006", "year": 2025,
        "title": "Feedback dashboards and unit-level adherence: a stepped-wedge "
                 "trial (SYNTHETIC)",
        "authors": "Example L, Sample M",
        "journal": "Journal of Synthetic Hospital Epidemiology",
        "abstract": "A fabricated stepped-wedge trial of ward dashboards showing "
                    "unit-level adherence. Dashboards added 6 percentage points over "
                    "monitoring alone.",
        "pages": [
            ("RESULTS", ["Ward feedback dashboards showing unit-level adherence added "
                         "six percentage points over electronic monitoring alone.",
                         "The effect persisted across every step of the synthetic wedge."]),
        ],
    },
]

MANUSCRIPT = (
    "Electronic monitoring with unit-level feedback increases hand hygiene "
    "adherence in intensive care. "
    "Education-only programmes rarely sustain adherence beyond six months. "
    "Direct observation audits overestimate baseline adherence. "
    "Throughout this review, an adherence opportunity follows the WHO five "
    "moments definition."
)

CLAIMS = [
    {   # reviewed, multi-paper cluster incl. contrasting evidence; the third
        # source is attached unclassified and given its role afterwards
        "label": "Monitoring + feedback claim",
        "text": "Electronic monitoring with unit-level feedback increases hand "
                "hygiene adherence in intensive care.",
        "query": "electronic monitoring unit-level feedback adherence",
        "attach": [("90000001", "Direct support",
                    "Synthetic cluster RCT; OR 2.1 (1.6-2.8)."),
                   ("90000006", "Direct support",
                    "Synthetic stepped-wedge; dashboards +6 points."),
                   ("90000003", "Contrasting evidence",
                    "Education-only pooled effect small and unstable: the effect "
                    "is not from awareness alone.")],
        "classify_later": "90000003",
        "review": True,
    },
    {   # reviewed, single support; the sentence is reworded and linked again
        "label": "Education-only decay claim",
        "text": "Education-only programmes rarely sustain adherence beyond six "
                "months.",
        "query": "education alone adherence decayed six months",
        "attach": [("90000003", "Direct support",
                    "Decay to baseline within six months in 9/11 synthetic trials.")],
        # Both wordings have the same length on purpose: the citation behind
        # the sentence then stays in its place. With another length the app
        # wants the citation repaired before the claim can be linked again.
        "reword": ("rarely sustain", "seldom sustain"),
        "review": True,
    },
    {   # draft with a limitation role, deliberately left unreviewed; its label
        # is corrected, a wrong passage is removed, its citation is repaired
        "label": "Audit overestimation claim",
        "first_label": "Audit claim",
        "text": "Direct observation audits overestimate baseline adherence.",
        "query": "overt observation audits overestimated adherence percentage points",
        "attach": [("90000004", "Direct support",
                    "Overt vs covert gap of 17 points in the synthetic comparison.")],
        "extra": [("90000004", "Hawthorne effect largest first audit week",
                   "Limitation",
                   "Single synthetic setting; first-week effect largest.")],
        "mistake": "90000002",
        "citation_edit": ("&", "and"),
        "review": False,
    },
    {   # will be broken on purpose -> needs_review (claim drift demo)
        "label": "Opportunity definition claim",
        "text": "Throughout this review, an adherence opportunity follows the WHO "
                "five moments definition.",
        "query": "opportunity five WHO moments definition",
        "attach": [("90000005", "Definition",
                    "Counting rule: once per moment per patient contact.")],
        "review": False,
    },
]


def make_pdf(paper: dict) -> bytes:
    buf = BytesIO()
    page = canvas.Canvas(buf, pagesize=letter)
    page.setFont("Helvetica-Bold", 13)
    page.drawString(72, 750, paper["title"][:90])
    page.setFont("Helvetica-Oblique", 9)
    page.drawString(72, 732, "SYNTHETIC DATA, generated for the Evidica Evidence "
                             "Chain demo. Not a real publication.")
    page.setFont("Helvetica-Bold", 12)
    page.drawString(72, 700, "ABSTRACT")
    page.setFont("Helvetica", 10)
    y = 682
    for line in _wrap(paper["abstract"], 92):
        page.drawString(72, y, line)
        y -= 14
    page.showPage()
    for section, sentences in paper["pages"]:
        page.setFont("Helvetica-Bold", 12)
        page.drawString(72, 740, section)
        page.setFont("Helvetica", 10)
        y = 716
        for sentence in sentences:
            for line in _wrap(sentence, 92):
                page.drawString(72, y, line)
                y -= 14
            y -= 8
        page.showPage()
    page.save()
    return buf.getvalue()


def _wrap(text: str, width: int) -> list[str]:
    words, lines, current = text.split(), [], ""
    for word in words:
        if len(current) + len(word) + 1 > width:
            lines.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    if current:
        lines.append(current)
    return lines


def must(response, step: str):
    if response.status_code != 200:
        raise SystemExit(f"[demo] {step} failed ({response.status_code}): "
                         f"{response.text[:400]}")
    return response.json()


def main() -> None:
    # overwrite-in-place: some mounted filesystems refuse deletes, and every
    # artifact below is rewritten in full anyway
    (OUT / "unpacked").mkdir(parents=True, exist_ok=True)

    must(client.post("/api/settings", json=ACTOR), "set audit actor")

    # 1) synthetic library + PDFs (uploaded through the real endpoint -> indexed)
    for paper in PAPERS:
        pipe.db.upsert_paper(Paper(
            pmid=paper["pmid"], title=paper["title"], authors=paper["authors"],
            journal=paper["journal"], year=paper["year"], doi=paper["doi"],
            abstract=paper["abstract"], stream="demo"))
        uploaded = must(client.post(
            f"/api/papers/{paper['pmid']}/pdf", content=make_pdf(paper),
            headers={"content-type": "application/pdf",
                     "x-evidica-filename": f"synthetic_{paper['pmid']}.pdf"}),
            f"upload PDF {paper['pmid']}")
        assert uploaded["index_status"] == "ready", uploaded

    # 2) manuscript
    draft = must(client.get("/api/manuscript"), "read manuscript")
    saved = must(client.put("/api/manuscript", json={
        "title": "Hand hygiene adherence interventions: SYNTHETIC demo review",
        "body": MANUSCRIPT, "citation_style": "apa",
        "revision": draft["revision"]}), "save manuscript")
    revision = saved["revision"]

    # 3) evidence groups: exact selection -> persisted BM25 -> attach -> review
    def save_body(body: str, step: str) -> dict:
        current = must(client.get("/api/manuscript"), f"read for {step}")
        return must(client.put("/api/manuscript", json={
            "title": current["title"], "body": body,
            "citation_style": current["citation_style"],
            "revision": current["revision"]}), step)

    def attach(base, revision, query, source_id, role, note):
        """Search for the claim and attach the passage of that source. Gives the
        revision of the manuscript afterwards and the id of the new link."""
        searched = must(client.post(f"{base}/search", json={
            "query": query, "limit": 8, "revision": revision}), f"search for {source_id}")
        result = next(item for item in searched["results"]
                      if item["source_id"] == source_id)
        attached = must(client.post(f"{base}/evidence", json={
            "search_run_id": searched["id"], "source_id": source_id,
            "passage_id": result["id"], "evidence_role": role,
            "note": note, "revision": revision}), f"attach {source_id}")
        link_id = next(item["id"] for item in attached["group"]["evidence"]
                       if (item["source_id"], item["passage_id"]) == (source_id, result["id"]))
        return attached["manuscript"]["revision"], link_id

    for claim in CLAIMS:
        base = "/api/manuscript/evidence-groups"
        body = must(client.get("/api/manuscript"), "re-read manuscript")["body"]
        start = body.index(claim["text"])
        created = must(client.post(base, json={
            "start": start, "end": start + len(claim["text"]), "revision": revision,
            "label": claim.get("first_label", claim["label"])}),
            f"create group {claim['label']}")
        base = f"{base}/{created['group']['id']}"
        # The label is corrected after the claim was created.
        if "first_label" in claim:
            must(client.patch(base, json={"label": claim["label"], "revision": revision}),
                 f"rename {claim['label']}")

        plan = ([(claim["query"], s, r, n) for s, r, n in claim["attach"]] +
                [(q, s, r, n) for s, q, r, n in claim.get("extra", [])])
        for query, source_id, role, note in plan:
            if source_id == claim.get("classify_later"):
                # Attached first, and given its role and its note afterwards.
                revision, link_id = attach(base, revision, query, source_id, "Unclassified", "")
                must(client.patch(f"{base}/evidence/{link_id}", json={
                    "evidence_role": role, "note": note, "revision": revision}),
                    f"classify {source_id} in {claim['label']}")
            else:
                revision, _ = attach(base, revision, query, source_id, role, note)
        # A passage of the wrong paper is attached and removed again.
        if "mistake" in claim:
            revision, link_id = attach(base, revision, claim["query"], claim["mistake"],
                                       "Background", "")
            removed = must(client.request(
                "DELETE", f"{base}/evidence/{link_id}", json={"revision": revision}),
                f"remove {claim['mistake']} from {claim['label']}")
            revision = removed["manuscript"]["revision"]
        # The citation is edited by hand in the text. That locks the claim until a
        # human repairs the citation.
        if "citation_edit" in claim:
            old, new = claim["citation_edit"]
            group = must(client.get(base), "read group")["group"]
            body = must(client.get("/api/manuscript"), "read for citation edit")["body"]
            edited = group["citation_text"].replace(old, new)
            assert edited != group["citation_text"], group["citation_text"]
            revision = save_body(
                body[:group["citation_start"]] + edited + body[group["citation_end"]:],
                "save hand-edited citation")["revision"]
            repaired = must(client.post(f"{base}/citation/repair", json={
                "start": group["citation_start"],
                "end": group["citation_start"] + len(edited), "revision": revision}),
                f"repair citation of {claim['label']}")
            revision = repaired["manuscript"]["revision"]
        # The sentence is reworded, so its anchor is lost until a human links the
        # claim to the new sentence.
        if "reword" in claim:
            old, new = claim["reword"]
            reworded = claim["text"].replace(old, new)
            body = must(client.get("/api/manuscript"), "read for rewording")["body"]
            saved = save_body(body.replace(claim["text"], reworded), "save reworded claim")
            start = saved["body"].index(reworded)
            relinked = must(client.post(f"{base}/reanchor", json={
                "start": start, "end": start + len(reworded),
                "revision": saved["revision"]}), f"relink {claim['label']}")
            revision = relinked["manuscript"]["revision"]
        if claim["review"]:
            reviewed = must(client.post(f"{base}/review", json={"revision": revision}),
                            f"review {claim['label']}")
            assert reviewed["group"]["status"] == "reviewed"

    # 4) claim drift: reword the definition claim -> its anchor goes missing and
    #    the group locks as needs_review (the human must re-anchor; no guessing)
    body = must(client.get("/api/manuscript"), "read for drift")["body"]
    save_body(body.replace(
        "an adherence opportunity follows the WHO five moments definition",
        "opportunities are counted per the 2020 synthetic consensus rules"),
        "save drifted manuscript")

    # 5) one legacy unassigned-inbox item (v1.1-style citation evidence)
    inbox = must(client.post("/api/manuscript/evidence",
                             json={"text": "Dispenser placement at the point of care "
                                           "changes adherence immediately.",
                                   "limit": 5}), "legacy find evidence")
    hit = next(item for item in inbox["results"]
               if item["source_id"] == "90000002")
    must(client.post(f"/api/manuscript/citations/90000002",
                     json={"passage_id": hit["id"]}), "legacy citation insert")

    # 6) verify + export through the real audit endpoints
    verify = must(client.get("/api/manuscript/evidence-chain/verify"), "verify")
    assert verify["valid"] is True, verify
    exported = client.get("/api/manuscript/evidence-chain/export")
    assert exported.status_code == 200, exported.text
    zip_path = OUT / "evidence-chain-demo.zip"
    zip_path.write_bytes(exported.content)
    with zipfile.ZipFile(BytesIO(exported.content)) as archive:
        archive.extractall(OUT / "unpacked")
    kinds = {event["event_type"] for event in json.loads(
        (OUT / "unpacked" / "evidence-chain.json").read_text(encoding="utf-8"))["events"]}
    assert len(kinds) == 8, sorted(kinds)

    groups = must(client.get("/api/manuscript/evidence-groups"),
                  "list groups")["groups"]
    summary = {
        "generated_with": f"Evidica v{__version__} real code paths (FastAPI TestClient)",
        "synthetic": True,
        "papers": [{"pmid": p["pmid"], "doi": p["doi"], "title": p["title"]}
                   for p in PAPERS],
        "groups": [{"label": g["label"], "status": g["effective_status"],
                    "evidence_count": len(g.get("evidence", []))}
                   for g in groups],
        "audit": verify,
    }
    (OUT / "demo-summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary["groups"], indent=2))
    print(f"[demo] OK -> {OUT}")
    print(f"[demo] browse the same data in the app:\n"
          f"       EVIDICA_WORK_DIR={WORK} PYTHONPATH=src python3 -m evidica.cli serve\n"
          f"       then open the Synthesis tab.")


if __name__ == "__main__":
    main()
