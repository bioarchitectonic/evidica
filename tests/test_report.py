"""The Evidence Chain reports: the PDF and the Markdown file show one content."""
import copy
import json
import re
import shutil
import subprocess
from io import BytesIO
from pathlib import Path

import pdfplumber
import pytest

from evidica import __version__
from evidica.report import (evidence_chain_html, evidence_chain_markdown,
                            evidence_chain_pdf, report_view)
from test_evidence_chain import _attach, _ready_store
from test_verify import _without_passages

ASSETS = Path(__file__).parents[1] / "src" / "evidica" / "assets"
FONT = ASSETS / "fonts" / "NotoSansKR-Regular.ttf"
VERIFIER = ASSETS / "evidence_chain_verify.js"
VECTORS = Path(__file__).parent / "fixtures" / "evidence_chain"
NODE = shutil.which("node")
# Runs the verifier file as it ships: the chain check on the vectors, the whole
# check on records.
IN_NODE = """
const verifier = require(process.argv[1]);
const input = JSON.parse(require("fs").readFileSync(process.argv[2], "utf8"));
process.stdout.write(JSON.stringify({
  vectors: input.vectors.map((vector) => verifier.chainErrors(vector.events)),
  records: input.records.map((record) => verifier.verifyRecord(record))}));
"""


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    """The data of an export with one reviewed claim, half of it in Korean."""
    manuscripts, chain, group = _ready_store(
        tmp_path_factory.mktemp("store"), "한글 주장 문장은 근거와 연결된다. And a Latin half.")
    _attach(manuscripts, chain, group)
    hashes = {"123": "a" * 64}
    chain.review(group["id"], expected_revision=manuscripts.get()["revision"],
                 current_hashes=hashes, actor_name="Reviewer", actor_role="Author")
    return json.loads(json.dumps(chain.export_data(current_hashes=hashes)))


def _pdf_text(pdf):
    with pdfplumber.open(BytesIO(pdf)) as document:
        return [page.extract_text() or "" for page in document.pages], [
            char for page in document.pages for char in page.chars]


def test_the_view_holds_summary_claims_sources_and_history(data):
    view = report_view(data)
    assert (view["complete"], view["reviewed"]) == (True, "1 of 1 claims reviewed")
    assert (view["events"], view["chain"]) == ("3 events", "chain valid")
    assert view["writer"] == f"Evidica {__version__}" and view["head"] == data["audit"]["head_hash"]
    claim, = view["claims"]
    assert (claim["number"], claim["status"]) == ("C1", "reviewed")
    assert claim["review"].startswith("reviewed by Reviewer, ")
    item, = claim["evidence"]
    assert (item["role"], item["source"]) == ("Direct support", "S1")
    assert item["place"] == "Page 4 · Results · file at export: current"
    source, = view["sources"]
    assert (source["claims"], source["hash"]) == (["C1"], "a" * 12)
    assert source["identifiers"] == ["PMID 123"] and source["cite"] == "Han J (2026). Frozen paper."
    assert [(row["decision"], row["detail"], row["claim"]) for row in view["history"]] == [
        ("Claim created", "", "C1"), ("Evidence attached", "Direct support", "C1"),
        ("Reviewed", "", "C1")]
    assert view["history"][-1]["hash"] == data["audit"]["head_hash"][:10]


def test_the_markdown_report_has_the_four_parts_and_keeps_its_tables_whole(data):
    changed = copy.deepcopy(data)
    changed["groups"][0]["evidence"][0]["paper"]["title"] = "One | two"
    page = evidence_chain_markdown(changed)
    order = [page.index(part) for part in (
        "| Head hash | `" + data["audit"]["head_hash"], "| Check this export | `evidica verify ",
        "## Claims and evidence", "### C1. ", "- **Direct support** · S1 ",
        "> The exact source sentence supports the selected claim.",
        "Note: Checked against page four.", "## Sources", "## Decision history",
        "| Reviewed | C1 | Reviewer (Author) |")]
    assert order == sorted(order)
    assert "One \\| two" in page


def test_the_pdf_shows_the_same_parts_with_page_numbers(data):
    pages, chars = _pdf_text(evidence_chain_pdf(data, FONT))
    text = "\n".join(pages)
    for part in ("CLAIMS AND EVIDENCE", "SOURCES", "DECISION HISTORY", "DIRECT SUPPORT",
                 "REVIEWED", "한글 주장 문장은 근거와 연결된다", "evidica verify",
                 "The exact source sentence supports the selected claim.",
                 f"head {data['audit']['head_hash'][:12]}", f"Page 1 of {len(pages)}",
                 f"Page {len(pages)} of {len(pages)}"):
        assert part in text, part
    # Latin text is set in Inter, hashes in IBM Plex Mono, and Korean in Noto Sans KR.
    font_of = {}
    for char in chars:
        font_of.setdefault(char["text"], set()).add(char["fontname"].split("+")[-1])
    assert all("NotoSansKR" in name for name in font_of["한"] | font_of["글"])
    assert any("Inter" in name for name in font_of["C"])
    assert any("IBMPlexMono" in name for name in font_of["0"] | font_of["a"])


def test_a_quote_longer_than_a_page_runs_on_to_the_next(data):
    long = copy.deepcopy(data)
    words = " ".join(f"word{number}" for number in range(1500))
    long["groups"][0]["evidence"][0]["quote"] = words
    pages, _ = _pdf_text(evidence_chain_pdf(long, FONT))
    assert len(pages) >= 3
    assert "word0 " in "\n".join(pages) and "word1499" in "\n".join(pages)


def test_a_source_with_a_very_long_author_list_does_not_stop_the_export(data):
    long = copy.deepcopy(data)
    long["groups"][0]["evidence"][0]["paper"]["authors"] = ", ".join(
        f"Author{number} A" for number in range(450))          # about 4,000 characters
    pages, _ = _pdf_text(evidence_chain_pdf(long, FONT))
    assert "Author449 A" in "\n".join(pages)


def test_the_pdf_is_still_written_without_the_bundled_fonts(data):
    assert evidence_chain_pdf(data, None).startswith(b"%PDF")


def _record_of(page):
    return json.loads(re.search(r'<script type="application/json" id="record">(.*?)</script>',
                                page, re.S).group(1))


def test_the_page_shows_the_same_parts_and_carries_the_record(data):
    page = evidence_chain_html(data)
    order = [page.index(part) for part in (
        "<h1>Chain draft</h1>", data["audit"]["head_hash"], "evidica verify ",
        'id="verdict"', "<h2>Claims and evidence</h2>", '<details class="claim reviewed" open>',
        "한글 주장 문장은 근거와 연결된다", "The exact source sentence supports the selected claim.",
        "<h2>Sources</h2>", "<h2>Decision history</h2>", 'id="record"')]
    assert order == sorted(order)
    assert _record_of(page) == data
    # The verifier in the page is the file the tests run, to the byte.
    assert VERIFIER.read_text(encoding="utf-8") in page


def test_the_page_needs_nothing_from_outside_and_treats_the_record_as_text(data):
    hostile = copy.deepcopy(data)
    attack = '</script><script>alert(1)</script><img src=x onerror=alert(2)> & \u2028'
    hostile["groups"][0]["label"] = attack
    hostile["groups"][0]["evidence"][0]["note"] = attack
    page = evidence_chain_html(hostile)
    assert page.count("<script") == 3 and "<img" not in page and "<script>alert" not in page
    assert _record_of(page) == hostile
    block = re.search(r'id="record">(.*?)</script>', page, re.S).group(1)
    assert "<" not in block and "\u2028" not in block
    # Outside the record, the page of an ordinary export names no other file and no address.
    plain = evidence_chain_html(data)
    rest = plain.replace(re.search(r'id="record">(.*?)</script>', plain, re.S).group(1), "")
    assert "default-src 'none'" in rest
    assert not any(word in rest for word in ("src=", "href=", "@import", "url(", "http:", "https:"))


@pytest.mark.skipif(NODE is None, reason="Node is not installed")
def test_the_javascript_verifier_passes_the_vectors_and_checks_the_page_record(data, tmp_path):
    vectors = [json.loads(path.read_text(encoding="utf-8"))
               for path in sorted(VECTORS.glob("*.json"))]
    def forged(change):
        record = copy.deepcopy(data)
        change(record)
        return record

    def other_text(record):
        record["groups"][0]["claim"]["claim_text"] += " And more."

    def left_out(record):
        record["groups"].clear()

    def archived(record):
        record["groups"][0]["archived_at"] = 1.0

    def no_evidence(record):
        record["groups"][0]["evidence"] = []

    def listed_twice(record):
        record["groups"][0]["evidence"].append(copy.deepcopy(record["groups"][0]["evidence"][0]))

    def review_dropped(record):
        del record["events"][-1]
        record["audit"].update(event_count=2, head_hash=record["events"][-1]["event_hash"])

    def other_quote(record):
        record["groups"][0]["evidence"][0]["quote"] += " And one more sentence."

    def other_page(record):
        record["groups"][0]["evidence"][0]["page"] = True       # not the number the chain holds

    def other_file_hash(record):
        record["groups"][0]["evidence"][0]["document_sha256"] = "c" * 64

    def quote_in_a_list(record):                                # the same text once it is joined
        item = record["groups"][0]["evidence"][0]
        item["quote"] = [item["quote"]]

    # A draft whose evidence got another role after it was attached, with another quote.
    manuscripts, chain, group = _ready_store(tmp_path, "A second claim, left as a draft.")
    link = _attach(manuscripts, chain, group)["evidence"][0]["id"]
    chain.update_evidence(group["id"], link, expected_revision=manuscripts.get()["revision"],
                          evidence_role="Background", note="Read again.")
    draft = json.loads(json.dumps(chain.export_data(current_hashes={"123": "a" * 64})))
    draft["groups"][0]["evidence"][0]["quote"] += " And one more sentence."

    given = tmp_path / "input.json"
    given.write_text(json.dumps({"vectors": vectors, "records": [
        _record_of(evidence_chain_html(data)),
        *map(forged, (other_text, left_out, archived, no_evidence, listed_twice,
                      review_dropped, other_quote, other_page, other_file_hash,
                      quote_in_a_list, _without_passages)), draft]},
        ensure_ascii=False), encoding="utf-8")
    done = subprocess.run([NODE, "-e", IN_NODE, str(VERIFIER), str(given)],
                          capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)
    assert len(vectors) == 3
    for vector, got in zip(vectors, result["vectors"]):
        expected = vector["expected"]
        if expected["valid"]:
            assert got == {"errors": [], "head": expected["head_hash"]}
        else:
            assert got["errors"] == expected["errors"]
    sound, *forged, older, draft = result["records"]
    assert sound["verified"] is True and sound["head"] == data["audit"]["head_hash"]
    assert [check["check"] for check in sound["checks"]] == [
        "chain", "audit", "claims", "evidence", "reviews"]
    # The page fails what `evidica verify` fails, but for the review basis it cannot recompute.
    assert [[check["check"] for check in record["checks"] if not check["ok"]]
            for record in forged] == [["claims"], ["claims"], ["claims"], ["evidence"],
                                      ["evidence"], ["reviews"], ["evidence"], ["evidence"],
                                      ["evidence"], ["evidence"]]
    assert sound["checks"][3]["summary"].endswith("file hash of 1 of them")
    # A record of an earlier version, whose events hold no passage, passes as before.
    assert older["verified"] is True
    assert older["checks"][3]["summary"].endswith("file hash of 0 of them")
    assert [check["check"] for check in draft["checks"] if not check["ok"]] == ["evidence"]
