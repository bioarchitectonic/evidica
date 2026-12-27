"""`evidica manifest`: an export becomes an Evidence Manifest, or nothing is written."""
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from evidica.cli import main
from evidica.evidence_chain import evidence_chain_zip
from evidica.manifest import check_manifest
from evidica.verify import verify_export
from test_evidence_chain import _attach, _ready_store
from test_verify import _edited, _other_claim, _rezip

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "src" / "evidica" / "evidence_manifest.schema.json"
SPEC = ROOT / "docs" / "evidence-manifest" / "evidence-manifest-0.2-draft.md"
FILES = {"evidence-manifest.json", "evidence-manifest.md", "manifest.sha256"}
# What an export cannot say. The export records the actor as "Reviewer".
SIDECAR = {
    "license": "CC-BY-4.0",
    "project": {"id": "manifest-test",
                "contributors": [{"label": "R. Viewer", "role": "Investigation",
                                  "recorded_as": ["Reviewer"]}]},
    "computational_assistance": {
        "evidence_decisions": {"generative_ai": False},
        "claim_drafting": {"generative_ai": True,
                           "description": "Condensed from notes, then edited by hand."},
        "statement": "A language model helped condense notes into the claim sentence."},
}


def _export(folder, role="Direct support", note=None):
    """The bytes of an export with one claim and one piece of evidence, reviewed
    when the role allows a review."""
    manuscripts, chain, group = _ready_store(folder)
    attached = _attach(manuscripts, chain, group, role=role)
    hashes = {"123": "a" * 64}
    if note is not None:
        chain.update_evidence(group["id"], attached["evidence"][0]["id"], note=note,
                              expected_revision=manuscripts.get()["revision"],
                              actor_name="Reviewer", actor_role="Author")
    if role != "Unclassified":
        chain.review(group["id"], expected_revision=manuscripts.get()["revision"],
                     current_hashes=hashes, actor_name="Reviewer", actor_role="Author")
    font = ROOT / "src" / "evidica" / "assets" / "fonts" / "NotoSansKR-Regular.ttf"
    return evidence_chain_zip(chain.export_data(current_hashes=hashes), font)


@pytest.fixture(scope="module")
def export(tmp_path_factory):
    return _export(tmp_path_factory.mktemp("store"))


def _run(tmp_path, export, sidecar=SIDECAR, *flags):
    (tmp_path / "export.zip").write_bytes(export)
    (tmp_path / "project.json").write_text(json.dumps(sidecar), encoding="utf-8")
    code = main(["manifest", str(tmp_path / "export.zip"), "--with",
                 str(tmp_path / "project.json"), "--out", str(tmp_path / "out"), *flags])
    return code, tmp_path / "out"


def _manifest(folder):
    return json.loads((folder / "evidence-manifest.json").read_text(encoding="utf-8"))


def test_a_sound_export_becomes_a_manifest_that_passes_its_checks(export, tmp_path):
    code, out = _run(tmp_path, export)
    assert code == 0 and {path.name for path in out.iterdir()} == FILES
    for line in (out / "manifest.sha256").read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ", 1)
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == digest
    text = (out / "evidence-manifest.json").read_text(encoding="utf-8")
    manifest = json.loads(text)
    assert check_manifest(manifest) == []
    assert (manifest["manifest_version"], manifest["completeness"]) == ("0.2-draft", "complete")
    claim, = manifest["claims"]
    item, = claim["evidence"]
    assert claim["text_sha256"] == hashlib.sha256(claim["text"].encode("utf-8")).hexdigest()
    assert item["role"] == "Direct support" and item["locator"]["page"] == 4
    assert item["quote_sha256"] == hashlib.sha256(
        b"The exact source sentence supports the selected claim.").hexdigest()
    assert item["retrieval"]["query"] == "exact claim supported"
    # The public label stands in for the recorded actor name, everywhere.
    assert claim["reviewed_by"] == item["added_by"] == "R. Viewer"
    assert '"Reviewer"' not in text and "recorded_as" not in text
    # No source wording and no manuscript: the hash and the place stand for the passage.
    assert "exact source sentence" not in text and '"body"' not in text
    report = verify_export(tmp_path / "export.zip")
    assert manifest["integrity"] == {
        "event_count": report["event_count"], "head_hash": report["head_hash"],
        "verified": True, "verified_at": manifest["generated_at"],
        "model": "tamper-evident", "events_included": False}
    assert {entry["block"] for entry in manifest["not_provided"]} == {
        "project.research_question", "search_strategy", "screening"}


def test_notes_are_released_only_on_request(export, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    _, left_out = _run(tmp_path / "a", export)
    item = _manifest(left_out)["claims"][0]["evidence"][0]
    assert "note" not in item
    assert [entry["path"] for entry in _manifest(left_out)["redactions"]] == [
        "claims[0].evidence[0].note"]
    page = (left_out / "evidence-manifest.md").read_text(encoding="utf-8")
    assert "Note: not included in this manifest" in page and "page four" not in page
    code, released = _run(tmp_path / "b", export, SIDECAR, "--include-notes")
    assert code == 0 and _manifest(released)["redactions"] == []
    assert _manifest(released)["claims"][0]["evidence"][0]["note"] == "Checked against page four."
    assert "Note: Checked against page four." in (
        released / "evidence-manifest.md").read_text(encoding="utf-8")


def test_the_manifest_is_valid_under_the_shipped_schema(export, tmp_path):
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    validator = jsonschema.Draft202012Validator(schema)
    for name, flags in (("a", ()), ("b", ("--include-notes",))):
        (tmp_path / name).mkdir()
        _, out = _run(tmp_path / name, export, SIDECAR, *flags)
        assert [error.message for error in validator.iter_errors(_manifest(out))] == []
    # And the schema is not empty words: it refuses what the format rules out.
    wrong = _manifest(out)
    wrong["claims"][0]["evidence"][0]["role"] = "Unclassified"
    wrong["manuscript"] = {"body": "text"}
    assert len(list(validator.iter_errors(wrong))) == 2


# The draft is CC BY 4.0 and is left out of the source distribution.
with_the_draft = pytest.mark.skipif(not SPEC.exists(), reason="no specification draft here")


@with_the_draft
def test_the_draft_specification_names_every_field_of_the_schema():
    names = set()

    def collect(node):
        if isinstance(node, dict):
            names.update(node.get("properties", {}))
            for value in node.values():
                collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)

    collect(json.loads(SCHEMA.read_text(encoding="utf-8")))
    text = SPEC.read_text(encoding="utf-8")
    assert len(names) > 60
    assert [name for name in sorted(names) if not re.search(rf"\b{name}\b", text)] == []


@with_the_draft
def test_the_example_of_the_draft_specification_is_valid_under_the_schema():
    jsonschema = pytest.importorskip("jsonschema")
    text = SPEC.read_text(encoding="utf-8")
    example = text[text.index("## 10."):].split("```json\n", 1)[1].split("\n```", 1)[0]
    validator = jsonschema.Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))
    assert [error.message for error in validator.iter_errors(json.loads(example))] == []


def _without(*path):
    sidecar = copy.deepcopy(SIDECAR)
    target = sidecar
    for key in path[:-1]:
        target = target[key]
    del target[path[-1]]
    return sidecar


def _no_cover():
    sidecar = copy.deepcopy(SIDECAR)
    del sidecar["project"]["contributors"][0]["recorded_as"]
    return sidecar


def _with(change):
    """An export whose first evidence item was changed in a field that `evidica
    verify` does not look at, with manifest.sha256 written again."""
    return lambda tmp, export: _rezip(export, _edited(
        lambda data: change(data["groups"][0]["evidence"][0])))


def _no_identifier(item):
    item["identifiers"] = []
    item["paper"]["doi"] = None


def _only_a_local_identifier(item):
    _no_identifier(item)
    item["identifiers"] = [{"scheme": "local", "value": "shelf-12"}]


def _no_identifier_and_an_escape(item):
    _no_identifier(item)
    item["source_id"] = "\x1b[1A\x1b[2KWrote evidence-manifest.json"


def _a_time_that_is_no_time(item):
    item["created_at"] = 1e30


# Paths of three kinds, and a web address that only looks like one. They are
# put together here so that this file holds no path.
PATHS = ["file:///" + "Users" + "/someone/paper.pdf", "PDF:/" + "home" + "/someone/paper.pdf",
         "Path=C:" + "\\Users\\someone\\paper.pdf"]
WEB_ADDRESS = "https://www.example.org/" + "home/page"


@pytest.mark.parametrize("build, sidecar, flags, says", [
    # the source record does not verify
    (lambda tmp, export: _rezip(export, _edited(_other_claim)), SIDECAR, (), "NOT verified"),
    # only the researcher can state these
    (None, _without("computational_assistance", "claim_drafting"), (), "claim_drafting"),
    (None, _without("computational_assistance", "statement"), (), "statement"),
    (None, _without("license"), (), "license"),
    (None, _without("project", "id"), (), "project.id"),
    # an actor name of the export that no contributor covers
    (None, _no_cover(), (), "'Reviewer'"),
    # an evidence item without a role
    (lambda tmp, export: _export(tmp / "s", role="Unclassified"), SIDECAR, (), "Unclassified"),
    # a note that carries an address or a file path is stopped when notes are released
    (lambda tmp, export: _export(tmp / "s", note="Ask someone@example.org about this."),
     SIDECAR, ("--include-notes",), "email address"),
    *((lambda tmp, export, path=path: _export(tmp / "s", note=f"See {path} for this."),
       SIDECAR, ("--include-notes",), "file path") for path in PATHS),
    # a source that nothing outside this computer can find
    (_with(_no_identifier), SIDECAR, (), "no persistent identifier"),
    (_with(_only_a_local_identifier), SIDECAR, (), "no persistent identifier"),
    # a value that passes `evidica verify` and is no time
    (_with(_a_time_that_is_no_time), SIDECAR, (), "expected shape"),
])
def test_nothing_is_written_when_the_manifest_would_be_wrong(
        export, tmp_path, capsys, build, sidecar, flags, says):
    code, out = _run(tmp_path, build(tmp_path, export) if build else export, sidecar, *flags)
    assert code == 1 and not out.exists()
    assert says in capsys.readouterr().out


def test_a_web_address_is_not_taken_for_a_file_path(tmp_path):
    code, out = _run(tmp_path, _export(tmp_path / "s", note=f"See {WEB_ADDRESS} for this."),
                     SIDECAR, "--include-notes")
    assert code == 0 and WEB_ADDRESS in (
        out / "evidence-manifest.json").read_text(encoding="utf-8")


def test_text_of_the_export_does_not_reach_the_terminal_raw(export, tmp_path, capsys):
    code, _ = _run(tmp_path, _with(_no_identifier_and_an_escape)(tmp_path, export))
    printed = capsys.readouterr().out
    assert code == 1 and "\x1b" not in printed and "?[1A?[2KWrote" in printed


def test_a_manifest_that_is_there_is_not_overwritten(export, tmp_path):
    assert _run(tmp_path, export)[0] == 0
    before = (tmp_path / "out" / "evidence-manifest.json").read_bytes()
    assert _run(tmp_path, export, SIDECAR, "--include-notes")[0] == 1
    assert (tmp_path / "out" / "evidence-manifest.json").read_bytes() == before


def test_an_export_from_1_2_5_or_earlier_gives_a_manifest_without_retrieval(export, tmp_path):
    def older(data):
        del data["generator"], data["search_runs"]
        for event in data["events"]:
            del event["event_json"]
    code, out = _run(tmp_path, _rezip(export, _edited(older)))
    manifest = _manifest(out)
    assert code == 0 and manifest["source_record"]["generator"] is None
    assert "retrieval" not in manifest["claims"][0]["evidence"][0]
    assert "retrieval" not in manifest["computational_assistance"]
    assert {"claims[].evidence[].retrieval", "computational_assistance.retrieval"} <= {
        entry["block"] for entry in manifest["not_provided"]}


def test_manifest_creates_no_work_folder(export, tmp_path):
    (tmp_path / "export.zip").write_bytes(export)
    (tmp_path / "project.json").write_text(json.dumps(SIDECAR), encoding="utf-8")
    home, work = tmp_path / "home", tmp_path / "work"
    home.mkdir()
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), EVIDICA_WORK_DIR=str(work))
    done = subprocess.run(
        [sys.executable, "-m", "evidica.cli", "manifest", str(tmp_path / "export.zip"),
         "--with", str(tmp_path / "project.json"), "--out", str(tmp_path / "out")],
        cwd=ROOT / "src", env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert not work.exists() and not (home / "Evidica").exists()
    assert not list(tmp_path.rglob("*.db"))
