"""Persisted provider connection checks, with no live network access."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import stat

import pytest

from evidica import settings
from evidica.db import Database
from evidica.search import (
    CandidateBatch,
    ProviderCapabilities,
    ProviderReadiness,
    ProviderRegistry,
    ProviderTransportError,
    SearchProvider,
)
from evidica.stages.search import SearchStage


def assert_owner_only(path):
    """The file can be read and written by its owner alone (mode 600)."""
    if os.name != "posix":
        # Windows has no such mode: os.chmod changes the read-only flag there
        # and nothing else. The rest of the test has run by now.
        pytest.skip("mode 600 is checked on macOS and Linux only")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


class ProbeProvider(SearchProvider):
    api_version = "fixture-v1"
    capabilities = ProviderCapabilities()

    def __init__(self, provider_id: str, *, failure=None):
        self.provider_id = provider_id
        self.display_name = provider_id.title()
        self.failure = failure
        self.probes = 0

    def readiness(self):
        return ProviderReadiness(configured=True, ready=True, detail="fixture")

    def probe(self):
        self.probes += 1
        if self.failure:
            raise self.failure
        return None

    def search(self, query, *, limit=100):
        return CandidateBatch(provider=self.provider_id, query=query)


def _stage(tmp_path, providers):
    db = Database(path=str(tmp_path / "health.db"))
    db.init()
    registry = ProviderRegistry(providers)
    return SearchStage(db, registry_factory=lambda: registry)


def test_health_checks_survive_restart_and_never_persist_raw_transport_errors(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(settings, "SETTINGS_PATH", tmp_path / "settings.json")
    settings.save({
        "search_provider_enabled": {
            "pubmed": True,
            "openalex": True,
            "europepmc": True,
            "crossref": False,
        },
    })
    hidden = "credential-from-request-url"
    pubmed = ProbeProvider(
        "pubmed",
        failure=ProviderTransportError(
            "pubmed",
            f"https://fixture.invalid/?api_key={hidden}",
            retryable=True,
        ),
    )
    stage = _stage(tmp_path, (pubmed, ProbeProvider("openalex"),
                              ProbeProvider("europepmc")))

    checked = stage.check_provider("pubmed")
    assert checked["health"] == "unavailable"
    assert checked["last_check_status"] == "error"
    assert checked["last_check_error"] == "Could not connect to the provider."
    assert hidden not in json.dumps(settings.provider_health())

    # A fresh SearchStage reads the stored result rather than process memory.
    restarted = _stage(tmp_path, (
        ProbeProvider("pubmed"), ProbeProvider("openalex"),
        ProbeProvider("europepmc"),
    ))
    persisted = {item["id"]: item for item in restarted.providers()}["pubmed"]
    assert persisted["health"] == "unavailable"
    assert persisted["last_check"] == checked["last_check"]


def test_parallel_provider_checks_are_atomic_and_settings_are_owner_only(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(settings, "SETTINGS_PATH", tmp_path / "settings.json")
    settings.save({
        "search_provider_enabled": {
            "pubmed": True,
            "openalex": True,
            "europepmc": True,
            "crossref": False,
        },
    })
    providers = (
        ProbeProvider("pubmed"),
        ProbeProvider("openalex"),
        ProbeProvider("europepmc"),
    )
    stage = _stage(tmp_path, providers)

    with ThreadPoolExecutor(max_workers=3) as pool:
        checked = list(pool.map(
            stage.check_provider, ("pubmed", "openalex", "europepmc")))

    assert {item["id"] for item in checked} == {
        "pubmed", "openalex", "europepmc"}
    health = settings.provider_health()
    assert set(health) == {"pubmed", "openalex", "europepmc"}
    assert {record["status"] for record in health.values()} == {"ok"}
    assert_owner_only(settings.SETTINGS_PATH)


def test_read_repairs_permissions_on_a_preexisting_v11_settings_file(
    tmp_path, monkeypatch,
):
    legacy = tmp_path / "settings.json"
    legacy.write_text(json.dumps({"ncbi_api_key": "legacy-secret"}),
                      encoding="utf-8")
    legacy.chmod(0o644)
    monkeypatch.setattr(settings, "SETTINGS_PATH", legacy)

    assert settings.effective()["ncbi_api_key"] == "legacy-secret"
    assert_owner_only(legacy)


def test_public_settings_expose_health_and_key_flags_but_never_key_values(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(settings, "SETTINGS_PATH", tmp_path / "settings.json")
    settings.save({
        "ncbi_api_key": "ncbi-health-secret",
        "openalex_api_key": "openalex-health-secret",
    })
    settings.record_provider_health("pubmed", {
        "checked_at": 123.0,
        "status": "ok",
        "error": None,
        "error_code": None,
    })

    public = settings.public()
    encoded = json.dumps(public)
    assert public["ncbi_api_key_configured"] is True
    assert public["openalex_api_key_configured"] is True
    assert public["search_provider_health"]["pubmed"]["status"] == "ok"
    assert "ncbi-health-secret" not in encoded
    assert "openalex-health-secret" not in encoded
