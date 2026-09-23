"""Deterministic coordination between search writes and Library maintenance."""
from __future__ import annotations

import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

from evidica import settings
from evidica.db import Database
from evidica.models import Paper
from evidica.pipeline import Pipeline
from evidica.search import (
    CandidateBatch,
    EnrichmentResult,
    ProviderCapabilities,
    ProviderReadiness,
    ProviderRegistry,
    SearchProvider,
)
from evidica.stages.search import SearchMaintenanceConflict, SearchStage
import evidica.stages.search as searchmod
import evidica.web.app as appmod


class ControlledProvider(SearchProvider):
    provider_id = "pubmed"
    display_name = "PubMed fixture"
    api_version = "fixture-v1"
    capabilities = ProviderCapabilities(reports_total=True)

    def __init__(self, *, started=None, release=None):
        self.started = started
        self.release = release

    def readiness(self):
        return ProviderReadiness(configured=True, ready=True, detail="fixture")

    def search(self, query, *, limit=100):
        query = self.validate_query(query)
        if self.started:
            self.started.set()
        if self.release and not self.release.wait(timeout=3):
            raise RuntimeError("fixture provider release timed out")
        return CandidateBatch(
            provider=self.provider_id,
            query=query,
            candidates=[],
            total=0,
            api_version=self.api_version,
        )


def _configured_stage(tmp_path, monkeypatch, provider, *, crossref=None):
    monkeypatch.setattr(settings, "SETTINGS_PATH", tmp_path / "settings.json")
    settings.save({
        "search_provider_enabled": {
            "pubmed": True,
            "openalex": False,
            "europepmc": False,
            "crossref": crossref is not None,
        },
    })
    db = Database(path=str(tmp_path / "maintenance.db"))
    db.init()
    registry = ProviderRegistry((provider,))
    stage = SearchStage(
        db,
        registry_factory=lambda: registry,
        crossref_factory=(lambda: crossref) if crossref is not None else None,
    )
    stage.save_plan([{
        "provider": "pubmed",
        "query": "fixture native query",
        "enabled": True,
        "limit": 10,
    }], stream="s1")
    return db, stage


def _wait_for_terminal(stage, run_id, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = stage.get_run(run_id)
        if run["status"] in {"completed", "partial", "failed", "interrupted"}:
            return run
        time.sleep(0.01)
    pytest.fail(f"search run {run_id} did not finish")


def test_queued_run_is_registered_before_background_thread_launch(
    tmp_path, monkeypatch,
):
    db, stage = _configured_stage(
        tmp_path, monkeypatch, ControlledProvider())
    captured = {}

    class DeferredThread:
        def __init__(self, *, target, args=(), **_kwargs):
            captured["target"] = target
            captured["args"] = args

        def start(self):
            captured["started"] = True

    # Freeze only the launch boundary. Once restored, invoking the captured
    # worker uses real threads inside ThreadPoolExecutor.
    with monkeypatch.context() as patch:
        patch.setattr(searchmod.threading, "Thread", DeferredThread)
        queued = stage.start_run(stream="s1", background=True)

    assert queued["status"] == "queued"
    assert captured["started"] is True
    with pytest.raises(SearchMaintenanceConflict):
        with stage.library_maintenance():
            pytest.fail("queued search must prevent Library maintenance")

    captured["target"](*captured["args"])
    assert stage.get_run(queued["run_id"])["status"] == "completed"
    with stage.library_maintenance():
        assert db.get_search_run(queued["run_id"])["status"] == "completed"


def test_maintenance_admission_rejects_instead_of_waiting_for_registration_lock(
    tmp_path, monkeypatch,
):
    _db, stage = _configured_stage(
        tmp_path, monkeypatch, ControlledProvider())
    lock_held = threading.Event()
    release = threading.Event()

    def hold_registration_lock():
        with stage._coordination_lock:
            lock_held.set()
            release.wait(timeout=3)

    holder = threading.Thread(target=hold_registration_lock, daemon=True)
    holder.start()
    assert lock_held.wait(timeout=1)
    started_at = time.monotonic()
    try:
        with pytest.raises(SearchMaintenanceConflict):
            with stage.library_maintenance():
                pytest.fail("maintenance must not wait for registration")
        assert time.monotonic() - started_at < 0.25
    finally:
        release.set()
        holder.join(timeout=1)


def test_crossref_inflight_blocks_maintenance_until_worker_finishes(
    tmp_path, monkeypatch,
):
    started = threading.Event()
    release = threading.Event()

    class BlockingCrossref:
        def enrich(self, doi):
            started.set()
            if not release.wait(timeout=3):
                raise RuntimeError("fixture Crossref release timed out")
            return EnrichmentResult(
                provider="crossref", doi=doi, status="ok", fields={})

    db, stage = _configured_stage(
        tmp_path, monkeypatch, ControlledProvider(),
        crossref=BlockingCrossref())
    db.upsert_paper(Paper(
        pmid="crossref-maintenance", title="Incomplete",
        doi="10.5555/maintenance",
    ))

    stage._schedule_enrichment(
        "crossref-maintenance", "10.5555/maintenance", is_new=True)
    assert started.wait(timeout=1)
    try:
        with pytest.raises(SearchMaintenanceConflict):
            with stage.library_maintenance():
                pytest.fail("in-flight enrichment must prevent maintenance")
    finally:
        release.set()

    deadline = time.monotonic() + 3
    while True:
        try:
            with stage.library_maintenance():
                break
        except SearchMaintenanceConflict:
            if time.monotonic() >= deadline:
                pytest.fail("enrichment did not release maintenance gate")
            time.sleep(0.01)


def test_clear_and_restore_return_409_without_changes_during_active_run(
    tmp_path, monkeypatch,
):
    started = threading.Event()
    release = threading.Event()
    db, stage = _configured_stage(
        tmp_path, monkeypatch,
        ControlledProvider(started=started, release=release),
    )
    db.upsert_paper(Paper(pmid="maintenance-sentinel", title="Must remain"))
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    restore_source = backup_dir / "evidica_maintenance_fixture.db"
    with db.conn() as source, sqlite3.connect(restore_source) as target:
        source.backup(target)

    isolated = Pipeline(db)
    isolated.search = stage
    monkeypatch.setattr(appmod, "pipe", isolated)
    forbidden_calls = []

    def forbidden_backup(*_args, **_kwargs):
        forbidden_calls.append("backup")
        raise AssertionError("destructive helper ran while search was active")

    monkeypatch.setattr(appmod, "_backup_db", forbidden_backup)
    client = TestClient(appmod.app)

    launched = client.post("/api/search/runs", json={"stream": "s1"})
    assert launched.status_code == 202
    run_id = launched.json()["run_id"]
    assert started.wait(timeout=1)
    try:
        cleared = client.post("/api/library/clear")
        restored = client.post(
            "/api/library/restore", json={"backup": restore_source.name})
        for response in (cleared, restored):
            assert response.status_code == 409
            assert response.json()["code"] == "library_maintenance_conflict"
        assert forbidden_calls == []
        assert db.get("maintenance-sentinel")["title"] == "Must remain"
        assert not list(tmp_path.glob(".evidica_restore_*.db"))
    finally:
        release.set()
    assert _wait_for_terminal(stage, run_id)["status"] == "completed"


def test_search_routes_return_409_without_creating_run_during_maintenance(
    tmp_path, monkeypatch,
):
    db, stage = _configured_stage(
        tmp_path, monkeypatch, ControlledProvider())
    isolated = Pipeline(db)
    isolated.search = stage
    monkeypatch.setattr(appmod, "pipe", isolated)
    client = TestClient(appmod.app)

    with stage.library_maintenance():
        modern = client.post("/api/search/runs", json={"stream": "s1"})
        legacy = client.post("/api/search", json={
            "query": "legacy query",
            "stream": "s1",
            "retmax": 10,
            "engine": "pubmed",
        })

    for response in (modern, legacy):
        assert response.status_code == 409
        assert response.json()["code"] == "library_maintenance_conflict"
    assert stage.list_runs(limit=10) == []
