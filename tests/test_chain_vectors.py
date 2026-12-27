"""The Evidence Chain test vectors (tests/fixtures/evidence_chain) and the chain check."""
import json
from pathlib import Path

import pytest

from evidica.evidence_chain import chain_errors
from evidica.manuscript import canonical_json

VECTORS = Path(__file__).parent / "fixtures" / "evidence_chain"


def _load(name):
    return json.loads((VECTORS / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", sorted(path.name for path in VECTORS.glob("*.json")))
def test_the_chain_check_gives_the_expected_result(name):
    vector = _load(name)
    events = [{"id": index, **event} for index, event in enumerate(vector["events"])]
    errors, head = chain_errors(events)
    expected = vector["expected"]
    if expected["valid"]:
        assert not errors
        assert (len(events), head) == (expected["event_count"], expected["head_hash"])
    else:
        assert [{"index": error["index"], "error": error["error"]}
                for error in errors] == expected["errors"]


def test_the_sound_chain_holds_the_cases_it_is_there_for():
    texts = [event["event_json"] for event in _load("all-event-types.json")["events"]]
    events = [json.loads(text) for text in texts]
    assert {event["event_type"] for event in events} == {
        "group_created", "group_updated", "group_reanchored", "group_reviewed",
        "evidence_added", "evidence_updated", "evidence_removed", "citation_repaired"}
    assert any(event["payload"].get("archived") is True for event in events)
    assert not all(text.isascii() for text in texts)
    # Serialising a parsed event again gives the text that was hashed. `evidica
    # verify` relies on this for an export that has no event_json.
    assert [canonical_json(event) for event in events] == texts
