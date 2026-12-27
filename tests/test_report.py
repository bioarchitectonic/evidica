"""The Evidence Chain reports: the PDF and the Markdown file show one content."""
import copy
import json
from io import BytesIO
from pathlib import Path

import pdfplumber
import pytest

from evidica import __version__
from evidica.report import evidence_chain_markdown, evidence_chain_pdf, report_view
from test_evidence_chain import _attach, _ready_store

FONT = (Path(__file__).parents[1] / "src" / "evidica" / "assets" / "fonts"
        / "NotoSansKR-Regular.ttf")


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
