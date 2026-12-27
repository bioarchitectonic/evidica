"""`evidica verify`: an exported Evidence Chain is checked from its files alone."""
import copy
import hashlib
import io
import json
import os
import subprocess
import sys
import tracemalloc
import zipfile
from pathlib import Path

import pytest

from evidica.cli import main
from evidica.evidence_chain import EvidenceChainStore, evidence_chain_zip
from evidica.manuscript import ManuscriptStore, canonical_json
from evidica.verify import load_export, verify_export
from test_evidence_chain import _attach, _result

ROOT = Path(__file__).resolve().parents[1]
FONT = ROOT / "src" / "evidica" / "assets" / "fonts" / "NotoSansKR-Regular.ttf"
CHECKS = ["files", "chain", "audit", "claims", "evidence", "reviews"]
HASHES = {"123": "a" * 64, "456": "b" * 64}


def _record(folder):
    """A store with two claims: the first has one piece of evidence and is
    reviewed, the second is a draft."""
    first, second = "정확한 주장 문장 is supported by local evidence.", "A second claim, still a draft."
    manuscripts = ManuscriptStore(folder / "manuscripts.db")
    draft = manuscripts.save(title="Chain draft", body=first + " " + second, expected_revision=0)
    chain = EvidenceChainStore(manuscripts)
    who = dict(actor_name="Reviewer", actor_role="Author")
    reviewed = chain.create_group(start=0, end=len(first),
                                  expected_revision=draft["revision"], **who)
    chain.create_group(start=len(first) + 1, end=len(first) + 1 + len(second),
                       expected_revision=draft["revision"], **who)
    _attach(manuscripts, chain, reviewed)
    chain.review(reviewed["id"], expected_revision=manuscripts.get()["revision"],
                 current_hashes=HASHES, **who)
    return manuscripts, chain, reviewed


@pytest.fixture(scope="module")
def sound(tmp_path_factory):
    """The bytes of the export of that store."""
    _, chain, _ = _record(tmp_path_factory.mktemp("store"))
    return evidence_chain_zip(chain.export_data(current_hashes=HASHES), FONT)


def _zip(members):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    return out.getvalue()


def _rezip(export, edit):
    with zipfile.ZipFile(io.BytesIO(export)) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    edit(members)
    return _zip(members)


def _edited(change):
    """An edit to the JSON by a careful hand: manifest.sha256 is written again."""
    def edit(members):
        data = json.loads(members["evidence-chain.json"])
        change(data)
        members["evidence-chain.json"] = json.dumps(data, ensure_ascii=False).encode("utf-8")
        members["manifest.sha256"] = "".join(
            f"{hashlib.sha256(payload).hexdigest()}  {name}\n"
            for name, payload in members.items() if name != "manifest.sha256").encode()
    return edit


def _failed(tmp_path, export):
    path = tmp_path / "export.zip"
    path.write_bytes(export)
    return [check["check"] for check in verify_export(path)["checks"] if not check["ok"]]


def test_a_sound_export_verifies_as_a_zip_and_as_a_folder(sound, tmp_path, capsys):
    path = tmp_path / "export.zip"
    path.write_bytes(sound)
    assert main(["verify", str(path)]) == 0
    assert "Verified." in capsys.readouterr().out
    with zipfile.ZipFile(path) as archive:
        archive.extractall(tmp_path / "unpacked")
    report = verify_export(tmp_path / "unpacked")
    assert report["verified"] and report["event_count"] == 4
    assert [check["check"] for check in report["checks"]] == CHECKS
    assert report["checks"][4]["summary"].endswith("file hash of 1 of them")
    assert report["checks"][5]["summary"].startswith("1 reviewed")


# The events of the sound export, in order: claim 1 created, claim 2 created,
# evidence attached to claim 1, claim 1 reviewed.
def _other_role(data):
    event = data["events"][2]
    event["event_json"] = event["event_json"].replace("Direct support", "Background")


def _other_actor(data):
    data["events"][0]["actor_name"] = "Someone else"


def _other_parsed_event(data):
    data["events"][0]["event"]["payload"]["claim_hash"] = "0" * 64


def _last_event_dropped(data):
    data["events"].pop()


def _other_claim(data):
    data["groups"][0]["claim"]["claim_text"] += " And more."


def _other_note(data):
    data["groups"][0]["evidence"][0]["note"] = "Not checked."


def _rehashed(group):
    """What a careful hand does next: every hash of the group is computed again."""
    claim = group["claim"]
    claim["claim_hash"] = hashlib.sha256(claim["claim_text"].encode("utf-8")).hexdigest()
    group["review_basis_hash"] = EvidenceChainStore._review_basis(group, group["evidence"])


def _other_claim_with_new_hashes(data):
    _other_claim(data)
    _rehashed(data["groups"][0])


def _other_note_with_new_hashes(data):
    _other_note(data)
    _rehashed(data["groups"][0])


def _draft_shown_as_reviewed(data):
    data["groups"][1]["effective_status"] = "reviewed"


def _claim_left_out(data):
    del data["groups"][1]


def _claim_shown_as_archived(data):
    data["groups"][0]["archived_at"] = 1.0


def _evidence_left_out(data):
    data["groups"][0]["evidence"] = []
    _rehashed(data["groups"][0])


def _claim_listed_twice(data):
    data["groups"].append(copy.deepcopy(data["groups"][1]))


def _other_quote(data):
    data["groups"][0]["evidence"][0]["quote"] += " And one more sentence."


def _other_page(data):
    data["groups"][0]["evidence"][0]["page"] += 1


def _other_file_hash(data):
    data["groups"][0]["evidence"][0]["document_sha256"] = "c" * 64
    _rehashed(data["groups"][0])


def _called_complete(data):
    data["verification_status"] = "complete"      # the second claim is a draft


def _quote_in_a_list(data):
    item = data["groups"][0]["evidence"][0]
    item["quote"] = [item["quote"]]       # JavaScript would read it as the same text


def _without_passages(data):
    """The record as a version before 1.2.6 wrote it: no event holds a passage.
    The chain is hashed again from its first event, so it is sound."""
    previous = ""
    for event in data["events"]:
        parsed = json.loads(event["event_json"])
        for key in ("quote_sha256", "page", "document_sha256"):
            parsed["payload"].pop(key, None)
        event["event"], event["event_json"] = parsed, canonical_json(parsed)
        event["previous_event_hash"] = previous
        previous = event["event_hash"] = hashlib.sha256(
            (previous + event["event_json"]).encode("utf-8")).hexdigest()
    data["audit"]["head_hash"] = previous


@pytest.mark.parametrize("change, failed", [
    (_other_role, ["chain", "evidence"]),
    (_other_actor, ["chain"]),
    (_other_parsed_event, ["chain"]),
    (_last_event_dropped, ["audit", "reviews"]),     # the dropped event was the review
    (_other_claim, ["claims"]),
    (_other_note, ["reviews"]),
    # The hashes agree with the changed content, and the chain still holds the old ones.
    (_other_claim_with_new_hashes, ["claims", "reviews"]),
    (_other_note_with_new_hashes, ["reviews"]),
    # Nothing is hashed wrongly here. The record only says something the chain does not.
    (_draft_shown_as_reviewed, ["reviews"]),
    (_claim_left_out, ["claims"]),
    (_claim_shown_as_archived, ["claims"]),
    (_evidence_left_out, ["evidence", "reviews"]),
    (_claim_listed_twice, ["claims"]),
    # The passage of an evidence item: its attachment event holds the hash of
    # the quote, the page and the file hash.
    (_other_quote, ["evidence"]),
    (_other_page, ["evidence"]),
    (_other_file_hash, ["evidence", "reviews"]),
    (_quote_in_a_list, ["evidence"]),
    (_called_complete, ["reviews"]),
])
def test_a_changed_record_fails_the_check_that_covers_it(sound, tmp_path, change, failed):
    assert _failed(tmp_path, _rezip(sound, _edited(change))) == failed


def test_a_review_that_a_later_decision_ended_does_not_stand(tmp_path):
    # Reviewed, then contrasting evidence is attached. The record is put back
    # the way it was at the review, with the contrasting evidence gone.
    manuscripts, chain, group = _record(tmp_path)
    at_review = chain.export_data(current_hashes=HASHES)
    other = {**_result(source_id="456", passage_id=8, document_hash="b" * 64),
             "page": 1, "text": "2026"}
    revision = manuscripts.get()["revision"]
    run = chain.record_search(group["id"], query="contrasting source", results=[other],
                              result_limit=8, expected_revision=revision)
    paper = {key: other[key] for key in ("pmid", "source_id", "source_kind", "title",
                                         "authors", "journal", "year", "doi")}
    chain.add_evidence(group["id"], search_run_id=run["id"],
                       passage={**other, "text_original": other["text"]}, paper=paper,
                       identifiers=[], provenance=[], evidence_role="Contrasting evidence",
                       note="", expected_revision=revision)
    later = chain.export_data(current_hashes=HASHES)
    assert _failed(tmp_path, evidence_chain_zip(later, FONT)) == []

    put_back = copy.deepcopy(later)
    put_back["groups"][0] = at_review["groups"][0]
    assert _failed(tmp_path, evidence_chain_zip(put_back, FONT)) == ["evidence", "reviews"]
    # The same in a draft: one of the two pieces of evidence is left out.
    left_out = copy.deepcopy(later)
    del left_out["groups"][0]["evidence"][1]
    assert _failed(tmp_path, evidence_chain_zip(left_out, FONT)) == ["evidence"]
    # And one more is slipped in under the id of a real one, with another quote.
    twin = copy.deepcopy(later)
    extra = copy.deepcopy(twin["groups"][0]["evidence"][1])
    extra.update(evidence_role="Direct support", quote="A sentence that was never attached.")
    twin["groups"][0]["evidence"].insert(0, extra)
    assert _failed(tmp_path, evidence_chain_zip(twin, FONT)) == ["evidence"]
    # The claim is a draft now, so no review covers it. The chain still holds
    # each passage, also after its role and its note were changed.
    chain.update_evidence(group["id"], later["groups"][0]["evidence"][1]["id"],
                          expected_revision=manuscripts.get()["revision"],
                          evidence_role="Background", note="Read again.")
    updated = chain.export_data(current_hashes=HASHES)
    assert _failed(tmp_path, evidence_chain_zip(updated, FONT)) == []
    # The quote was the text "2026" on page 1: a number and True are not the same.
    for change in ({"quote": "Another sentence."}, {"quote": 2026}, {"page": True},
                   {"document_sha256": "c" * 64}):
        forged = copy.deepcopy(updated)
        forged["groups"][0]["evidence"][1].update(change)
        assert _failed(tmp_path, evidence_chain_zip(forged, FONT)) == ["evidence"]


def test_an_export_calls_itself_complete_only_for_what_its_claims_show(tmp_path):
    manuscripts, chain, reviewed = _record(tmp_path)
    who = dict(actor_name="Reviewer", actor_role="Author")
    draft = next(group for group in chain.list_groups() if group["id"] != reviewed["id"])
    chain.update_group(draft["id"], expected_revision=manuscripts.get()["revision"],
                       archived=True, **who)
    # One claim is reviewed. The other one is archived, which does not count.
    complete = chain.export_data(current_hashes=HASHES)
    assert complete["verification_status"] == "complete"
    assert _failed(tmp_path, evidence_chain_zip(complete, FONT)) == []
    # Versions up to 1.2.5 also counted archived claims: an export may say less.
    assert _failed(tmp_path, evidence_chain_zip(
        {**complete, "verification_status": "incomplete"}, FONT)) == []
    # The source file has changed since the review, so the app asks for a new one.
    stale = chain.export_data(current_hashes={"123": "f" * 64})
    assert stale["verification_status"] == "incomplete"
    assert _failed(tmp_path, evidence_chain_zip(
        {**stale, "verification_status": "complete"}, FONT)) == ["reviews"]
    # With the reviewed claim archived too, no claim is left that counts.
    chain.update_group(reviewed["id"], expected_revision=manuscripts.get()["revision"],
                       archived=True, **who)
    none_left = chain.export_data(current_hashes=HASHES)
    assert none_left["verification_status"] == "incomplete"
    assert _failed(tmp_path, evidence_chain_zip(
        {**none_left, "verification_status": "complete"}, FONT)) == ["reviews"]


def test_a_file_changed_or_missing_after_the_export_fails_the_file_check(sound, tmp_path):
    def longer(members):
        members["evidence-chain.md"] += b"One more line.\n"

    def gone(members):
        del members["evidence-chain.pdf"]

    assert _failed(tmp_path, _rezip(sound, longer)) == ["files"]
    assert _failed(tmp_path, _rezip(sound, gone)) == ["files"]


def test_an_export_from_1_2_5_or_earlier_still_verifies(sound, tmp_path):
    def older(data):
        _without_passages(data)
        del data["generator"], data["search_runs"]
        for event in data["events"]:
            del event["event_json"]
    path = tmp_path / "older.zip"
    path.write_bytes(_rezip(sound, _edited(older)))
    report = verify_export(path)
    assert report["verified"] and report["generator"] is None
    assert "serialised again" in report["checks"][1]["summary"]
    assert report["checks"][4]["summary"].endswith("file hash of 0 of them")

    # Such a chain holds no passage, so a changed quote is beyond it.
    def older_with_another_quote(data):
        older(data)
        _other_quote(data)
    path.write_bytes(_rezip(sound, _edited(older_with_another_quote)))
    assert verify_export(path)["verified"]
    # A real one: the demo as Evidica 1.2.2 exported it.
    report = verify_export(ROOT / "tests" / "fixtures" / "evidence_chain" / "export-1.2.2.zip")
    assert report["verified"] and report["event_count"] == 13
    assert report["checks"][4]["summary"].endswith("file hash of 0 of them")


def test_the_demo_that_ships_verifies_and_holds_every_kind_of_event():
    demo = ROOT / "examples" / "evidence-chain-demo" / "out"
    for export in (demo / "evidence-chain-demo.zip", demo / "unpacked"):
        report = verify_export(export)
        assert report["verified"], report
        assert report["checks"][4]["summary"].endswith("file hash of 7 of them")
    record = load_export(demo / "unpacked")
    # The numbers and the states that the README files name.
    kinds = {event["event_type"] for event in record["events"]}
    assert (len(record["events"]), len(kinds)) == (19, 8)
    assert [group["effective_status"] for group in record["groups"]] == [
        "reviewed", "reviewed", "draft", "needs_review"]


def test_an_export_of_another_tool_is_read(sound, tmp_path, capsys):
    def another(data):
        data["generator"] = {"name": "Another tool"}
    path = tmp_path / "export.zip"
    path.write_bytes(_rezip(sound, _edited(another)))
    assert main(["verify", str(path)]) == 0
    assert "written by Another tool" in capsys.readouterr().out


def test_verify_creates_no_work_folder_and_reports_through_the_exit_code(sound, tmp_path):
    good, bad = tmp_path / "good.zip", tmp_path / "bad.zip"
    good.write_bytes(sound)
    bad.write_bytes(_rezip(sound, _edited(_last_event_dropped)))
    home, work = tmp_path / "home", tmp_path / "work"
    home.mkdir()
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home),
               EVIDICA_WORK_DIR=str(work))

    def run(*args):
        return subprocess.run([sys.executable, "-m", "evidica.cli", "verify", *map(str, args)],
                              cwd=ROOT / "src", env=env, capture_output=True, text=True)

    assert run(good).returncode == 0
    result = run(bad, "--json")
    assert result.returncode == 1 and json.loads(result.stdout)["verified"] is False
    assert not work.exists() and not (home / "Evidica").exists()
    assert not list(tmp_path.rglob("*.db"))


def test_what_is_not_an_export_is_refused_without_a_crash(sound, tmp_path, monkeypatch, capsys):
    assert main(["verify", str(tmp_path / "missing.zip")]) == 1
    assert "NOT verified: not a readable" in capsys.readouterr().out
    path = tmp_path / "export.zip"
    path.write_bytes(_rezip(sound, lambda members: members.pop("manifest.sha256")))
    assert "manifest.sha256 is missing" in verify_export(path)["error"]
    # a download that broke: some bytes inside the packed data are different
    broken = bytearray(sound)
    place = sound.index(b"evidence-chain.json") + 60
    broken[place:place + 4] = b"\x00\xff\x00\xff"
    path.write_bytes(bytes(broken))
    assert main(["verify", str(path), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["verified"] is False
    path.write_bytes(sound)
    with zipfile.ZipFile(path, "a") as archive, pytest.warns(UserWarning, match="Duplicate"):
        archive.writestr("evidence-chain.json", "{}")       # a second copy of one name
    assert "unpack to one file" in verify_export(path)["error"]
    path.write_bytes(sound)
    monkeypatch.setattr("evidica.verify.MAX_BYTES", 100)
    assert "too large" in verify_export(path)["error"]


@pytest.mark.parametrize("twin", [
    "EVIDENCE-CHAIN.JSON", "evidence-chain.json.",                    # one file on macOS or Windows
    "./evidence-chain.json", "folder\\evidence-chain.json", "C:evidence-chain.json",
    "evidence-chain.json\t", "evidence-chain.json;1", "evidence-chain.json "])
def test_a_second_member_that_unpacks_onto_a_checked_file_is_refused(sound, tmp_path, twin):
    # The honest member would be the one that is checked, and after unpacking
    # the other one would lie in its place.
    def add(members):
        members[twin] = members["evidence-chain.json"].replace(b"exact", b"wrong")
    path = tmp_path / "export.zip"
    path.write_bytes(_rezip(sound, add))
    report = verify_export(path)
    assert report["verified"] is False and " in the archive " in report["error"]


def test_a_member_named_differently_at_its_data_is_refused(sound, tmp_path):
    # The list of the archive says "evidence-notes.text", the entry itself says
    # "evidence-chain.json". Some programs unpack by the second name.
    def add(members):
        members["evidence-notes.text"] = members["evidence-chain.json"].replace(b"exact", b"wrong")
    packed = _rezip(sound, add)
    assert packed.count(b"evidence-notes.text") == 2            # at the data, and in the list
    path = tmp_path / "export.zip"
    path.write_bytes(packed.replace(b"evidence-notes.text", b"evidence-chain.json", 1))
    report = verify_export(path)
    assert report["verified"] is False and "differ" in report["error"]


def test_the_result_for_an_archive_says_to_check_the_folder_too(sound, tmp_path):
    path = tmp_path / "export.zip"
    path.write_bytes(sound)
    assert "after unpacking" in verify_export(path)["not_checked"]
    with zipfile.ZipFile(path) as archive:
        archive.extractall(tmp_path / "unpacked")
    assert "after unpacking" not in verify_export(tmp_path / "unpacked")["not_checked"]


def test_a_member_is_read_no_further_than_the_size_the_archive_states(sound, tmp_path):
    # 48 MB that pack into a few kilobytes, stated in the archive as 2 bytes.
    with zipfile.ZipFile(io.BytesIO(sound)) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    packed = bytearray(_zip({"evidence-chain.md": b"\0" * (48 << 20), **{
        name: payload for name, payload in members.items() if name != "evidence-chain.md"}}))
    entry = packed.index(b"PK\x01\x02")                 # the first entry of the directory
    packed[entry + 24:entry + 28] = (2).to_bytes(4, "little")
    path = tmp_path / "export.zip"
    path.write_bytes(bytes(packed))
    tracemalloc.start()
    try:
        report = verify_export(path)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert report["verified"] is False and "CRC" in report["error"]
    assert peak < (16 << 20)


def test_text_from_the_export_cannot_send_control_characters_to_the_terminal(
        sound, tmp_path, capsys):
    def escape(data):
        data["events"][0]["id"] = "\x1b[1A\x1b[2KVerified."
        data["generator"]["name"] = "\u202eEvidica\x9b"
    path = tmp_path / "export.zip"
    path.write_bytes(_rezip(sound, _edited(escape)))
    assert main(["verify", str(path)]) == 1
    out = capsys.readouterr().out
    assert "\x1b" not in out and "?[1A?[2KVerified." in out and "\u202e" not in out
    assert main(["verify", str(path), "--json"]) == 1
    assert capsys.readouterr().out.isascii()
