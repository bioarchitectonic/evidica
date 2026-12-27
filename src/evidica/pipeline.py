"""The single entry point that ties the stages together."""
from .db import Database
from .stages.search import SearchStage
from .stages.triage import TriageStage
from .stages.sync import SyncStage
from .stages.ingest import IngestStage
from .stages.export import ExportStage
from .stages.download import DownloadStage


class Pipeline:
    def __init__(self, db: Database = None):
        self.db = db or Database()
        self.db.init()
        self.search = SearchStage(self.db)
        self.triage = TriageStage(self.db)      # Obsidian -> Evidica (one-way import)
        self.sync = SyncStage(self.db)          # Obsidian <-> Evidica (bidirectional)
        self.ingest = IngestStage(self.db)      # import papers from scraped notes
        self.export = ExportStage(self.db)      # write library -> .md (by stream) / .csv
        self.download = DownloadStage(self.db)

    def stats(self):
        return self.db.stats()
