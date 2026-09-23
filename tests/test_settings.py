"""normalize_streams — id sanitising, de-dup, colour fallback, blank allowed."""
from evidica import settings

def test_normalize_dedup_sanitize_and_colour():
    out = settings.normalize_streams([
        {"id": "S1", "label": "Anatomy", "color": "#4f7d5d"},
        {"id": "s1", "label": "duplicate", "color": "#000000"},      # dup id -> dropped
        {"id": "sur gery!", "label": "Surgery", "color": "nope"},    # id cleaned, colour reset
        "not-a-dict",                                                 # skipped
    ])
    assert [s["id"] for s in out] == ["s1", "surgery"]
    assert out[0]["color"] == "#4f7d5d"
    assert out[1]["label"] == "Surgery"
    assert out[1]["color"] == "#7f8a95"   # invalid colour falls back to the default

def test_normalize_blank_is_allowed():
    assert settings.normalize_streams([]) == []
    assert settings.normalize_streams(None) == []

def test_re_color():
    assert settings.re_color("#abcDEF") is True
    assert settings.re_color("#xyz") is False
    assert settings.re_color("abcdef") is False        # missing '#'
    assert settings.re_color("#1234567") is False      # wrong length

def test_obsidian_vault_default_blank():
    # Obsidian is optional — default must be blank so the field shows its
    # placeholder/guide, not a fabricated path.
    assert settings.effective()["obsidian_vault"] == ""


def test_search_engine_default_and_persist():
    # v1.1: PubMed stays the default; the toggle's choice must survive a save
    # (regression guard — the Settings model has to accept search_engine).
    assert settings.effective()["search_engine"] == "pubmed"
    settings.save({"search_engine": "openalex"})
    assert settings.effective()["search_engine"] == "openalex"
    settings.save({"search_engine": "pubmed"})   # restore for other tests

def test_triage_sync_errors_without_vault():
    from evidica.db import Database
    from evidica.stages.triage import TriageStage
    db = Database(path=":memory:"); db.init()
    assert "error" in TriageStage(db).run(vault="")



def test_evidence_actor_name_and_role_are_local_persisted_labels():
    settings.save({"evidence_actor_name": "Dr. Reviewer",
                   "evidence_actor_role": "Reviewer"})
    values = settings.public()
    assert values["evidence_actor_name"] == "Dr. Reviewer"
    assert values["evidence_actor_role"] == "Reviewer"
    settings.save({"evidence_actor_role": "Not a role"})
    assert settings.effective()["evidence_actor_role"] == "Author"
    settings.save({"evidence_actor_name": "", "evidence_actor_role": "Author"})
