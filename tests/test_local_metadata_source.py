from evidica.db import Database
from evidica.models import Paper


def test_providerless_import_metadata_is_local_authoritative(tmp_path):
    db = Database(tmp_path / "evidica.db")
    db.init()
    db.upsert_paper(Paper(pmid="1", title="Imported verified title"))

    result = db.upsert_candidate_metadata(
        "1",
        {"provider": "pubmed", "title": "Later provider title"},
        provider="pubmed",
    )

    assert db.get("1")["title"] == "Imported verified title"
    assert result["preserved_fields"] == ["title"]
    assert db.metadata_sources_for("1")["title"]["source"] == "local"
