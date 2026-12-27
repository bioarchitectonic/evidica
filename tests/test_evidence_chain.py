"""Evidence Chain v1.2 claim anchors, snapshots, citation, and audit."""
import hashlib
import itertools
import json
import sqlite3
import zipfile
from io import BytesIO
from pathlib import Path

import pdfplumber
import pytest

from evidica import __version__
from evidica.db import Database
from evidica.evidence_chain import (EvidenceChainConflict, EvidenceChainStore,
                                    evidence_chain_zip)
from evidica.manuscript import ManuscriptStore
from evidica.models import Paper
from evidica.report import report_view


def _ready_store(tmp_path, body="This exact claim is supported by local evidence."):
    manuscripts = ManuscriptStore(tmp_path / "manuscripts.db")
    draft = manuscripts.save(title="Chain draft", body=body, expected_revision=0)
    chain = EvidenceChainStore(manuscripts)
    group = chain.create_group(start=0, end=len(body),
                               expected_revision=draft["revision"],
                               actor_name="Reviewer", actor_role="Author")
    return manuscripts, chain, group


def _result(source_id="123", passage_id=7, document_hash="a" * 64):
    return {
        "id": passage_id, "source_id": source_id, "source_kind": "library",
        "pmid": source_id, "title": "Frozen paper", "authors": "Han J",
        "journal": "Evidence", "year": 2026, "doi": "10.1000/example",
        "page": 4, "passage_order": 2, "section": "Results",
        "text": "The exact source sentence supports the selected claim.",
        "document_sha256": document_hash,
        "boxes": [{"x0": 1, "top": 2, "x1": 20, "bottom": 10}],
        "page_width": 600, "page_height": 800, "rank": 1,
        "relevance": 0.91, "strength": "High relevance",
        "matched_terms": ["exact", "claim"],
    }


def _attach(manuscripts, chain, group, role="Direct support"):
    result = _result()
    revision = manuscripts.get()["revision"]
    run = chain.record_search(group["id"], query="exact claim supported",
                              results=[result], result_limit=8,
                              expected_revision=revision,
                              actor_name="Reviewer", actor_role="Author")
    passage = {
        "id": result["id"], "source_id": result["source_id"],
        "text_original": result["text"], "page": result["page"],
        "section": result["section"], "boxes": result["boxes"],
        "page_width": result["page_width"], "page_height": result["page_height"],
        "document_sha256": result["document_sha256"],
    }
    paper = {key: result[key] for key in
             ("pmid", "source_id", "source_kind", "title", "authors",
              "journal", "year", "doi")}
    chain.add_evidence(
        group["id"], search_run_id=run["id"], passage=passage,
        paper=paper, identifiers=[{"scheme": "pmid", "value": "123"}],
        provenance=[{"run_id": "run_1", "provider": "pubmed",
                     "query": "native query", "original_rank": 4,
                     "dedup_status": "exact"}],
        evidence_role=role, note="Checked against page four.",
        expected_revision=revision, actor_name="Reviewer", actor_role="Author")
    return chain.get_group(group["id"], current_hashes={"123": "a" * 64})


def test_schema_v2_and_immutable_records(tmp_path):
    manuscripts, chain, group = _ready_store(tmp_path)
    _attach(manuscripts, chain, group)
    with manuscripts.conn() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 2
        snapshot_id = c.execute("SELECT id FROM evidence_snapshots").fetchone()[0]
        event_id = c.execute("SELECT id FROM evidence_events LIMIT 1").fetchone()[0]
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("UPDATE evidence_snapshots SET quote_snapshot='changed' WHERE id=?",
                      (snapshot_id,))
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("DELETE FROM evidence_events WHERE id=?", (event_id,))
    assert chain.verify_audit()["valid"] is True


def test_exact_anchor_relocation_missing_and_ambiguity(tmp_path):
    body = "This exact claim is supported by local evidence."
    manuscripts, chain, group = _ready_store(tmp_path, body)
    moved = manuscripts.save(title="Chain", body="Intro. " + body,
                              expected_revision=1)
    relocated = chain.get_group(group["id"])
    assert relocated["anchor_status"] == "anchored"
    assert relocated["anchor_start"] == len("Intro. ")

    changed = manuscripts.save(title="Chain", body="Intro. A different claim.",
                                expected_revision=moved["revision"])
    missing = chain.get_group(group["id"])
    assert missing["anchor_status"] == "missing"
    assert missing["status"] == "needs_review"

    manuscripts2, chain2, group2 = _ready_store(tmp_path / "second", body)
    manuscripts2.save(title="Chain", body="Intro. " + body + "\n" + body,
                      expected_revision=1)
    ambiguous = chain2.get_group(group2["id"])
    assert ambiguous["anchor_status"] == "ambiguous"
    assert ambiguous["status"] == "needs_review"


def test_search_result_is_required_and_frozen_snapshot_is_compact(tmp_path):
    manuscripts, chain, group = _ready_store(tmp_path)
    revision = manuscripts.get()["revision"]
    result = _result()
    run = chain.record_search(group["id"], query="exact claim", results=[result],
                              result_limit=8, expected_revision=revision)
    bad = dict(result, id=99)
    with pytest.raises(EvidenceChainConflict, match="saved search result"):
        chain.add_evidence(
            group["id"], search_run_id=run["id"],
            passage={**bad, "text_original": bad["text"]}, paper=bad,
            identifiers=[], provenance=[], evidence_role="Direct support", note="",
            expected_revision=revision)
    with pytest.raises(EvidenceChainConflict, match="passage changed"):
        chain.add_evidence(
            group["id"], search_run_id=run["id"],
            passage={**result, "text_original": "A different extracted passage."},
            paper=result, identifiers=[], provenance=[],
            evidence_role="Direct support", note="", expected_revision=revision)
    attached = _attach(manuscripts, chain, group)
    snapshot = attached["evidence"][0]
    assert snapshot["quote"].startswith("The exact source")
    assert snapshot["document_sha256"] == "a" * 64
    assert snapshot["provenance"][0]["provider"] == "pubmed"
    assert "raw_payload" not in json.dumps(snapshot["provenance"])


def test_evidence_and_managed_citation_are_one_transaction(tmp_path):
    manuscripts, chain, group = _ready_store(tmp_path)
    attached = _attach(manuscripts, chain, group)
    draft = manuscripts.get()
    assert attached["citation_status"] == "normal"
    assert attached["citation_text"] in draft["body"]
    assert len(attached["evidence"]) == 1
    assert len(draft["references"]) == 1

    result = _result(source_id="456", passage_id=8, document_hash="b" * 64)
    run = chain.record_search(group["id"], query="second exact source",
                              results=[result], result_limit=8,
                              expected_revision=draft["revision"])
    passage = {**result, "text_original": result["text"]}
    paper = {key: result.get(key) for key in
             ("pmid", "source_id", "source_kind", "title", "authors",
              "journal", "year", "doi")}
    chain.add_evidence(group["id"], search_run_id=run["id"], passage=passage,
                       paper=paper, identifiers=[], provenance=[],
                       evidence_role="Background", note="",
                       expected_revision=draft["revision"])
    updated = chain.get_group(group["id"])
    assert ";" in updated["citation_text"]
    assert updated["citation_text"].count("Han") == 2



def test_multiple_passages_from_same_paper_keep_one_citation_token(tmp_path):
    manuscripts, chain, group = _ready_store(tmp_path)
    first = _attach(manuscripts, chain, group)
    first_citation = first["citation_text"]
    revision = manuscripts.get()["revision"]
    result = _result(passage_id=9)
    result["text"] = "A second exact passage from the same paper adds context."
    result["page"] = 5
    run = chain.record_search(group["id"], query="second exact passage context",
                              results=[result], result_limit=8,
                              expected_revision=revision)
    passage = {**result, "text_original": result["text"]}
    paper = {key: result.get(key) for key in
             ("pmid", "source_id", "source_kind", "title", "authors",
              "journal", "year", "doi")}
    chain.add_evidence(group["id"], search_run_id=run["id"], passage=passage,
                       paper=paper, identifiers=[], provenance=[],
                       evidence_role="Background", note="second passage",
                       expected_revision=revision)
    updated = chain.get_group(group["id"])
    assert len(updated["evidence"]) == 2
    assert updated["citation_text"] == first_citation
    assert manuscripts.get()["body"].count(first_citation) == 1


def test_manual_citation_edit_locks_mutation_until_repair(tmp_path):
    manuscripts, chain, group = _ready_store(tmp_path)
    attached = _attach(manuscripts, chain, group)
    draft = manuscripts.get()
    old = attached["citation_text"]
    manual = " [manual citation]"
    edited_body = draft["body"].replace(old, manual)
    edited = manuscripts.save(title=draft["title"], body=edited_body,
                              expected_revision=draft["revision"])
    locked = chain.get_group(group["id"])
    assert locked["citation_status"] == "sync_needed"
    with pytest.raises(EvidenceChainConflict, match="Repair"):
        chain.update_evidence(group["id"], locked["evidence"][0]["id"],
                              expected_revision=edited["revision"],
                              evidence_role="Background")
    start = edited_body.index(manual)
    repaired = chain.repair_citation(group["id"], start=start,
                                     end=start + len(manual),
                                     expected_revision=edited["revision"],
                                     actor_name="Reviewer", actor_role="Reviewer")
    assert repaired["citation_status"] == "normal"
    assert repaired["citation_text"] in manuscripts.get()["body"]



def test_citation_style_change_requires_explicit_repair_and_uses_new_style(tmp_path):
    manuscripts, chain, group = _ready_store(tmp_path)
    attached = _attach(manuscripts, chain, group)
    draft = manuscripts.get()
    old = attached["citation_text"]
    styled = manuscripts.save(title=draft["title"], body=draft["body"],
                              citation_style="harvard",
                              expected_revision=draft["revision"])
    locked = chain.get_group(group["id"])
    assert locked["citation_status"] == "sync_needed"
    start = styled["body"].index(old)
    repaired = chain.repair_citation(group["id"], start=start,
                                     end=start + len(old),
                                     expected_revision=styled["revision"])
    assert repaired["citation_text"] == " (Han 2026)"
    assert repaired["citation_text"] in manuscripts.get()["body"]

    plain_store, plain_chain, plain_group = _ready_store(tmp_path / "plain")
    plain = plain_store.get()
    plain_store.save(title=plain["title"], body=plain["body"],
                     citation_style="harvard", expected_revision=plain["revision"])
    assert plain_chain.get_group(plain_group["id"])["status"] == "draft"


def test_review_requires_classified_current_evidence_and_is_invalidated(tmp_path):
    manuscripts, chain, group = _ready_store(tmp_path)
    attached = _attach(manuscripts, chain, group, role="Unclassified")
    with pytest.raises(EvidenceChainConflict, match="unclassified"):
        chain.review(group["id"], expected_revision=manuscripts.get()["revision"],
                     current_hashes={"123": "a" * 64})
    chain.update_evidence(group["id"], attached["evidence"][0]["id"],
                          expected_revision=manuscripts.get()["revision"],
                          evidence_role="Direct support", note="Reviewed.")
    reviewed = chain.review(group["id"], expected_revision=manuscripts.get()["revision"],
                            current_hashes={"123": "a" * 64},
                            actor_name="R", actor_role="Reviewer")
    assert reviewed["status"] == "reviewed"
    assert reviewed["review_basis_hash"]
    changed = chain.update_evidence(group["id"], reviewed["evidence"][0]["id"],
                                    expected_revision=manuscripts.get()["revision"],
                                    note="Changed after review")
    assert changed["status"] == "draft"
    with pytest.raises(EvidenceChainConflict, match="source_file_changed"):
        chain.review(group["id"], expected_revision=manuscripts.get()["revision"],
                     current_hashes={"123": "c" * 64})


def test_legacy_evidence_stays_unassigned(tmp_path):
    manuscripts, chain, group = _ready_store(tmp_path)
    with manuscripts.conn() as c:
        c.execute("""INSERT INTO citation_evidence
                     (manuscript_id,pmid,passage_id,quote_snapshot,page_snapshot,
                      section_snapshot,document_sha256,boxes_snapshot,created_at)
                     VALUES ('main','legacy',12,'Legacy quote',2,'Intro',?,'[]',1)""",
                  ("d" * 64,))
    unassigned = chain.legacy_unassigned()
    assert len(unassigned) == 1
    assert unassigned[0]["origin"] == "legacy_citation"
    assert chain.get_group(group["id"])["evidence"] == []




def test_reanchor_creates_immutable_version_and_remove_preserves_snapshot(tmp_path):
    manuscripts, chain, group = _ready_store(tmp_path)
    attached = _attach(manuscripts, chain, group)
    link_id = attached["evidence"][0]["id"]
    before = manuscripts.get()
    removed = chain.remove_evidence(group["id"], link_id,
                                    expected_revision=before["revision"],
                                    actor_name="Curator", actor_role="Curator")
    assert removed["evidence"] == []
    assert removed["citation_status"] == "none"
    assert removed["citation_text"] == ""
    assert "(Han, 2026)" not in manuscripts.get()["body"]
    with manuscripts.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM evidence_snapshots").fetchone()[0] == 1
        assert c.execute("SELECT removed_at FROM evidence_links").fetchone()[0]

    current = manuscripts.get()
    changed_body = "A newly written claim now has a different exact anchor."
    saved = manuscripts.save(title=current["title"], body=changed_body,
                              expected_revision=current["revision"])
    assert chain.get_group(group["id"])["anchor_status"] == "missing"
    reanchored = chain.reanchor(group["id"], start=0, end=len(changed_body),
                                expected_revision=saved["revision"],
                                actor_name="Reviewer", actor_role="Author")
    assert reanchored["current_version"] == 2
    assert reanchored["anchor_status"] == "anchored"
    assert [version["reason"] for version in reanchored["versions"]] == [
        "created", "reanchored"]


def test_hash_verifier_detects_out_of_band_event_tampering(tmp_path):
    manuscripts, chain, group = _ready_store(tmp_path)
    assert chain.verify_audit()["valid"] is True
    with manuscripts.conn() as c:
        c.execute("DROP TRIGGER evidence_events_no_update")
        c.execute("UPDATE evidence_events SET event_json='{}'")
    verified = chain.verify_audit()
    assert verified["valid"] is False
    assert verified["errors"][0]["error"] == "event_hash_mismatch"


@pytest.mark.parametrize("clock", [
    lambda: 1_800_000_000.0,
    lambda calls=itertools.count(): 1_800_000_000.0 - next(calls),
], ids=["repeats", "steps_back"])
def test_audit_chain_keeps_its_order_when_the_clock_repeats_or_steps_back(
        tmp_path, monkeypatch, clock):
    monkeypatch.setattr("time.time", clock)
    manuscripts, chain, group = _ready_store(tmp_path)
    _attach(manuscripts, chain, group)
    chain.review(group["id"], expected_revision=manuscripts.get()["revision"],
                 current_hashes={"123": "a" * 64},
                 actor_name="Reviewer", actor_role="Author")
    events = chain.events()
    stamps = [event["created_at"] for event in events]
    assert stamps == sorted(set(stamps)) and len(stamps) == 3
    assert [event["event_type"] for event in events] == [
        "group_created", "evidence_added", "group_reviewed"]
    assert chain.verify_audit()["valid"] is True


def test_audit_chain_keeps_its_order_when_two_requests_overlap(tmp_path):
    # A request reads the clock before it opens its transaction, so the one
    # that started first can write second, with the earlier time.
    manuscripts, chain, group = _ready_store(tmp_path)
    revision = manuscripts.get()["revision"]
    check = chain._require_revision

    def second_request_writes_first(*args):
        chain._require_revision = check
        chain.update_group(group["id"], expected_revision=revision,
                           label="second", actor_name="Reviewer")
        return check(*args)

    chain._require_revision = second_request_writes_first
    chain.update_group(group["id"], expected_revision=revision,
                       label="first", actor_name="Reviewer")
    assert [event["event"]["payload"].get("label")
            for event in chain.events()] == [None, "second", "first"]
    assert chain.verify_audit()["valid"] is True


def test_export_zip_has_json_markdown_pdf_and_valid_manifest(tmp_path):
    manuscripts, chain, group = _ready_store(tmp_path, "한글 근거 문장은 정확한 출처와 연결됩니다.")
    data = chain.export_data(current_hashes={})
    font = Path(__file__).parents[1] / "src" / "evidica" / "assets" / "fonts" / "NotoSansKR-Regular.ttf"
    payload = evidence_chain_zip(data, font)
    with zipfile.ZipFile(BytesIO(payload)) as archive:
        assert set(archive.namelist()) == {
            "evidence-chain.json", "evidence-chain.md", "evidence-chain.pdf",
            "evidence-chain.html", "manifest.sha256"}
        pdf_bytes = archive.read("evidence-chain.pdf")
        assert pdf_bytes.startswith(b"%PDF")
        with pdfplumber.open(BytesIO(pdf_bytes)) as document:
            assert "한글 근거 문장" in (document.pages[0].extract_text() or "")
        manifest = archive.read("manifest.sha256").decode()
        for line in manifest.splitlines():
            digest, name = line.split("  ", 1)
            assert hashlib.sha256(archive.read(name)).hexdigest() == digest
        exported = json.loads(archive.read("evidence-chain.json"))
        assert exported["verification_status"] == "incomplete"
        assert exported["audit"]["valid"] is True


def test_export_names_its_generator_and_carries_searches_and_hashed_event_text(tmp_path):
    manuscripts, chain, group = _ready_store(tmp_path)
    _attach(manuscripts, chain, group)
    # Through JSON and back, as a reader of the exported file gets it.
    data = json.loads(json.dumps(chain.export_data(current_hashes={"123": "a" * 64})))
    assert data["format"] == "evidica-evidence-chain-v1"
    assert data["generator"] == {"name": "Evidica", "version": __version__}
    run, = data["search_runs"]
    assert set(run) == {"id", "group_id", "version_number", "query", "algorithm",
                        "result_limit", "actor_name", "actor_role", "created_at"}
    assert run["query"] == "exact claim supported" and run["group_id"] == group["id"]
    assert run["id"] == data["groups"][0]["evidence"][0]["passage_search_run_id"]
    previous = ""
    for event in data["events"]:
        assert json.loads(event["event_json"]) == event["event"]
        assert event["event_hash"] == hashlib.sha256(
            (previous + event["event_json"]).encode("utf-8")).hexdigest()
        previous = event["event_hash"]
    assert previous == data["audit"]["head_hash"] and len(data["events"]) == 2


def test_the_attachment_event_holds_the_passage_as_the_export_shows_it(tmp_path):
    manuscripts, chain, group = _ready_store(tmp_path)
    _attach(manuscripts, chain, group)
    # A second passage whose page arrives as text and whose file hash is not
    # given. The database stores a number and an empty text, and the event has
    # to hold what the database gives back.
    other = {**_result(source_id="456", passage_id=8, document_hash=None), "page": "9"}
    revision = manuscripts.get()["revision"]
    run = chain.record_search(group["id"], query="second source", results=[other],
                              result_limit=8, expected_revision=revision)
    paper = {key: other[key] for key in ("pmid", "source_id", "source_kind", "title",
                                         "authors", "journal", "year", "doi")}
    chain.add_evidence(group["id"], search_run_id=run["id"],
                       passage={**other, "text_original": other["text"]}, paper=paper,
                       identifiers=[], provenance=[], evidence_role="Background", note="",
                       expected_revision=revision)
    data = json.loads(json.dumps(chain.export_data(current_hashes={"123": "a" * 64})))
    added = [event["event"]["payload"] for event in data["events"]
             if event["event_type"] == "evidence_added"]
    items = {item["id"]: item for item in data["groups"][0]["evidence"]}
    assert [(payload["page"], payload["document_sha256"]) for payload in added] == [
        (4, "a" * 64), (9, "")]
    for payload in added:
        item = items[payload["link_id"]]
        assert payload["quote_sha256"] == hashlib.sha256(
            item["quote"].encode("utf-8")).hexdigest()
        assert (payload["page"], payload["document_sha256"]) == (
            item["page"], item["document_sha256"])


def test_export_reads_its_groups_and_events_in_step(tmp_path):
    # An event written while an export is being read: the export has to show
    # the groups and the events of one moment.
    manuscripts, chain, group = _ready_store(tmp_path)
    read_groups = chain.list_groups

    def a_write_arrives_first(**kwargs):
        chain.list_groups = read_groups
        chain.update_group(group["id"], expected_revision=manuscripts.get()["revision"],
                           label="Written during the export", actor_name="Reviewer")
        return read_groups(**kwargs)

    chain.list_groups = a_write_arrives_first
    data = chain.export_data(current_hashes={})
    assert data["groups"][0]["label"] == "Written during the export"
    assert [event["event_type"] for event in data["events"]] == [
        "group_created", "group_updated"]
    assert data["audit"]["event_count"] == 2


def test_an_archived_claim_does_not_make_an_export_incomplete(tmp_path):
    first, second = "The first claim is supported by local evidence.", "A claim set aside."
    manuscripts = ManuscriptStore(tmp_path / "manuscripts.db")
    draft = manuscripts.save(title="Chain draft", body=first + " " + second, expected_revision=0)
    chain = EvidenceChainStore(manuscripts)
    kept = chain.create_group(start=0, end=len(first), expected_revision=draft["revision"])
    aside = chain.create_group(start=len(first) + 1, end=len(first) + 1 + len(second),
                               expected_revision=draft["revision"])
    _attach(manuscripts, chain, kept)
    hashes = {"123": "a" * 64}
    chain.review(kept["id"], expected_revision=manuscripts.get()["revision"],
                 current_hashes=hashes)
    assert chain.export_data(current_hashes=hashes)["verification_status"] == "incomplete"
    chain.update_group(aside["id"], expected_revision=manuscripts.get()["revision"],
                       archived=True)
    data = chain.export_data(current_hashes=hashes)
    assert (data["verification_status"], data["incomplete_groups"]) == ("complete", [])
    assert len(data["groups"]) == 2 and report_view(data)["reviewed"] == "1 of 1 claims reviewed"
    # With nothing but archived claims there is nothing to call complete.
    chain.update_group(kept["id"], expected_revision=manuscripts.get()["revision"],
                       archived=True)
    assert chain.export_data(current_hashes=hashes)["verification_status"] == "incomplete"


def test_the_pdf_font_is_a_static_file():
    # reportlab draws a variable font at its default weight only, and for the
    # variable Noto Sans KR that weight is Thin.
    font = (Path(__file__).parents[1] / "src" / "evidica" / "assets" / "fonts"
            / "NotoSansKR-Regular.ttf").read_bytes()
    tables = {font[12 + 16 * index:16 + 16 * index]
              for index in range(int.from_bytes(font[4:6], "big"))}
    assert b"glyf" in tables and b"fvar" not in tables


def test_manuscript_v1_to_v2_migration_is_backed_up_and_preserves_draft(tmp_path):
    path = tmp_path / "legacy-manuscripts.db"
    legacy = sqlite3.connect(path)
    legacy.executescript("""
        CREATE TABLE manuscripts (
          id TEXT PRIMARY KEY,title TEXT NOT NULL,body TEXT NOT NULL,
          citation_style TEXT NOT NULL,revision INTEGER NOT NULL,
          created_at REAL NOT NULL,updated_at REAL NOT NULL
        );
        INSERT INTO manuscripts VALUES
          ('main','Legacy draft','A preserved manuscript body.','apa',11,1,2);
        PRAGMA user_version=0;
    """)
    legacy.commit();legacy.close()
    store = ManuscriptStore(path)
    assert store.get()["body"] == "A preserved manuscript body."
    with store.conn() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 2
        tables = {row[0] for row in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"evidence_groups", "evidence_group_versions", "evidence_snapshots",
                "evidence_links", "evidence_events"} <= tables
    backups = list((tmp_path / "backups").glob(
        "evidica_manuscripts_before_schema_v2_*.db"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as backup:
        assert backup.execute("SELECT body FROM manuscripts").fetchone()[0] == (
            "A preserved manuscript body.")


def test_compact_library_discovery_provenance_excludes_raw_payload(tmp_path):
    db = Database(tmp_path / "library.db")
    db.init()
    db.upsert_paper(Paper(pmid="p1", title="Provenance paper"))
    with db.conn() as c:
        c.execute("""INSERT INTO search_runs
                     (id,status,created_at) VALUES ('run1','completed',1)""")
        c.execute("""INSERT INTO search_provider_runs
                     (run_id,provider,query,status,requested_limit,api_version,
                      created_at) VALUES ('run1','pubmed','native query','completed',20,
                                          'fixture-v1',1)""")
        c.execute("""INSERT INTO search_hits
                     (run_id,provider,provider_record_id,original_rank,paper_id,
                      candidate_json,raw_payload,dedup_status,library_status,
                      created_at,updated_at)
                     VALUES ('run1','pubmed','123',4,'p1','{}',
                             '{"secret":"must not freeze"}','exact','new',1,1)""")
    provenance = db.discovery_provenance_for("p1")
    assert provenance[0]["query"] == "native query"
    assert provenance[0]["original_rank"] == 4
    assert provenance[0]["api_version"] == "fixture-v1"
    assert "raw_payload" not in provenance[0]
    assert "must not freeze" not in json.dumps(provenance)
