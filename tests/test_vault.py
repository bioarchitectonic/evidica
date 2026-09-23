"""Vault path handling: the folder picker, live validation, and the ~/whitespace
hardening that prevents spurious 'vault not found'."""
from pathlib import Path

from fastapi.testclient import TestClient

import evidica.web.app as appmod
from evidica.web.app import app, _vault_info
from evidica.db import Database
from evidica.models import Paper
from evidica.stages.triage import TriageStage
from evidica.stages.sync import SyncStage, reset_state
from evidica import settings

client = TestClient(app)


def _make_vault(tmp_path, n=3):
    v = tmp_path / "Vault"
    (v / "sub").mkdir(parents=True)
    for i in range(n - 1):
        (v / f"note{i}.md").write_text("x", encoding="utf-8")
    (v / "sub" / "deep.md").write_text("x", encoding="utf-8")   # rglob finds subdirs
    return v


# ---- normalization ----------------------------------------------------
def test_vault_info_strips_and_counts(tmp_path):
    v = _make_vault(tmp_path, n=3)
    info = _vault_info(f"  {v}  ")                  # stray whitespace
    assert info["exists"] is True
    assert info["md_count"] == 3
    assert info["path"] == str(v)                   # trimmed


def test_vault_info_expands_tilde(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))       # never scan the real home
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    info = _vault_info("~")
    assert info["path"] == str(tmp_path)
    assert info["exists"] is True
    assert info["md_count"] == 0


def test_vault_info_missing(tmp_path):
    info = _vault_info(str(tmp_path / "nope"))
    assert info == {"path": str(tmp_path / "nope"), "exists": False, "md_count": 0}


def test_vault_info_blank():
    assert _vault_info("   ") == {"path": "", "exists": False, "md_count": 0}


# ---- endpoints --------------------------------------------------------
def test_vault_info_endpoint(tmp_path):
    v = _make_vault(tmp_path, n=2)
    r = client.get("/api/vault-info", params={"path": f"{v} "}).json()
    assert r["exists"] is True and r["md_count"] == 2 and r["path"] == str(v)


def test_pick_folder_returns_selected(tmp_path, monkeypatch):
    v = _make_vault(tmp_path, n=2)
    monkeypatch.setattr(appmod, "_choose_folder", lambda prompt="x": str(v))
    r = client.post("/api/pick-folder").json()
    assert r["path"] == str(v) and r["exists"] is True and r["md_count"] == 2


def test_pick_folder_cancelled(monkeypatch):
    monkeypatch.setattr(appmod, "_choose_folder", lambda prompt="x": None)
    assert client.post("/api/pick-folder").json() == {"cancelled": True}


def test_pick_folder_error_is_graceful(monkeypatch):
    def boom(prompt="x"):
        raise RuntimeError("no picker here")
    monkeypatch.setattr(appmod, "_choose_folder", boom)
    r = client.post("/api/pick-folder")
    assert r.status_code == 200                     # never a 500
    assert "no picker here" in r.json()["error"]


# ---- stages tolerate ~ / whitespace -----------------------------------
def test_stages_tolerate_trailing_whitespace(tmp_path):
    reset_state()
    settings.save({"search_streams": [{"id": "s1", "label": "S1", "color": "#3366cc"}]})
    v = tmp_path / "V"
    v.mkdir()
    (v / "n.md").write_text("Smith — PMID: 12345678 #core #s1\n", encoding="utf-8")
    db = Database(path=str(tmp_path / "t.db"))
    db.init()
    db.upsert_paper(Paper(pmid="12345678", title="x"))

    # a path with a trailing newline/space used to fail Path(vault).exists()
    r = TriageStage(db).run(vault=f"{v}\n ")
    assert r == {"updated": 1, "skipped_unknown_pmid": 0}
    assert db.get("12345678")["triage_tag"] == "core"

    s = SyncStage(db).run(vault=f"  {v}  ")
    assert "error" not in s
    reset_state()
