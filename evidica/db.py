"""SQLite data-access layer: every stage reads and writes the library here.

Design rules:

* A fresh search must never clobber curation already done.
* ``papers.pmid`` remains the legacy/local primary key so Manuscript, PDF,
  citation, archive, and sync references survive the v3 migration unchanged.
* Exact external identifiers are stored separately and are the only automatic
  identity mechanism.  Similar metadata can create a review candidate, never
  an automatic merge.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
import json
from pathlib import Path
import sqlite3
import time
from typing import Any, Optional
import uuid

from .config import DB_PATH
from .identity import (
    IdentityResolution,
    candidate_fingerprint,
    duplicate_reason,
    normalize_identifier,
    normalize_identifiers,
)
from .models import Paper
from .util import queries_from_raw, sqlite_conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
    pmid        TEXT PRIMARY KEY,
    title       TEXT, authors TEXT, journal TEXT, year INTEGER,
    doi         TEXT, abstract TEXT,
    stream      TEXT, triage_tag TEXT,
    pdf_status  TEXT DEFAULT 'none', pdf_path TEXT, pdf_source TEXT,
    notes_status TEXT DEFAULT 'none',
    raw         TEXT,
    created_at  REAL, updated_at REAL,
    archived_at REAL
);
CREATE INDEX IF NOT EXISTS idx_stream  ON papers(stream);
CREATE INDEX IF NOT EXISTS idx_triage  ON papers(triage_tag);
CREATE INDEX IF NOT EXISTS idx_pdf     ON papers(pdf_status);
CREATE INDEX IF NOT EXISTS idx_archived ON papers(archived_at);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pmid TEXT, stage TEXT, message TEXT, ts REAL
);
"""


SCHEMA_V3 = """
CREATE TABLE IF NOT EXISTS paper_identifiers (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_id         TEXT NOT NULL REFERENCES papers(pmid) ON DELETE CASCADE,
    scheme           TEXT NOT NULL,
    normalized_value TEXT NOT NULL,
    raw_value        TEXT,
    provider         TEXT,
    is_primary       INTEGER NOT NULL DEFAULT 0,
    created_at       REAL NOT NULL,
    updated_at       REAL NOT NULL,
    UNIQUE(scheme, normalized_value)
);
CREATE INDEX IF NOT EXISTS idx_paper_identifiers_paper
    ON paper_identifiers(paper_id);
CREATE INDEX IF NOT EXISTS idx_paper_identifiers_scheme
    ON paper_identifiers(scheme, normalized_value);

CREATE TABLE IF NOT EXISTS paper_metadata_sources (
    paper_id   TEXT NOT NULL REFERENCES papers(pmid) ON DELETE CASCADE,
    field_name TEXT NOT NULL,
    source     TEXT NOT NULL,
    priority   INTEGER NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY(paper_id, field_name)
);
CREATE INDEX IF NOT EXISTS idx_paper_metadata_sources_source
    ON paper_metadata_sources(source, paper_id);

CREATE TABLE IF NOT EXISTS search_plans (
    id         TEXT PRIMARY KEY,
    name       TEXT,
    stream     TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_search_plans_stream
    ON search_plans(stream, updated_at DESC);

CREATE TABLE IF NOT EXISTS search_plan_queries (
    plan_id          TEXT NOT NULL REFERENCES search_plans(id) ON DELETE CASCADE,
    provider         TEXT NOT NULL,
    query            TEXT NOT NULL DEFAULT '',
    enabled          INTEGER NOT NULL DEFAULT 1,
    result_limit     INTEGER NOT NULL DEFAULT 500,
    draft_unverified INTEGER NOT NULL DEFAULT 0,
    created_at       REAL NOT NULL,
    updated_at       REAL NOT NULL,
    PRIMARY KEY(plan_id, provider)
);

CREATE TABLE IF NOT EXISTS search_runs (
    id                   TEXT PRIMARY KEY,
    plan_id              TEXT REFERENCES search_plans(id) ON DELETE SET NULL,
    stream               TEXT,
    status               TEXT NOT NULL DEFAULT 'queued',
    raw_hits             INTEGER NOT NULL DEFAULT 0,
    unique_papers        INTEGER NOT NULL DEFAULT 0,
    collapsed_duplicates INTEGER NOT NULL DEFAULT 0,
    pending_review       INTEGER NOT NULL DEFAULT 0,
    conflicts            INTEGER NOT NULL DEFAULT 0,
    new_papers           INTEGER NOT NULL DEFAULT 0,
    existing_papers      INTEGER NOT NULL DEFAULT 0,
    error                TEXT,
    created_at           REAL NOT NULL,
    started_at           REAL,
    finished_at          REAL
);
CREATE INDEX IF NOT EXISTS idx_search_runs_created
    ON search_runs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_search_runs_plan
    ON search_runs(plan_id, created_at DESC);

CREATE TABLE IF NOT EXISTS search_provider_runs (
    run_id          TEXT NOT NULL REFERENCES search_runs(id) ON DELETE CASCADE,
    provider        TEXT NOT NULL,
    query           TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'queued',
    requested_limit INTEGER NOT NULL DEFAULT 500,
    api_version     TEXT,
    total_available INTEGER,
    fetched_count   INTEGER NOT NULL DEFAULT 0,
    raw_hits        INTEGER NOT NULL DEFAULT 0,
    request_count   INTEGER NOT NULL DEFAULT 0,
    rate_limit_json TEXT,
    latency_ms      INTEGER,
    error           TEXT,
    created_at      REAL NOT NULL,
    started_at      REAL,
    finished_at     REAL,
    PRIMARY KEY(run_id, provider)
);
CREATE INDEX IF NOT EXISTS idx_provider_runs_status
    ON search_provider_runs(status, created_at DESC);

CREATE TABLE IF NOT EXISTS search_hits (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id             TEXT NOT NULL,
    provider           TEXT NOT NULL,
    provider_record_id TEXT NOT NULL,
    original_rank      INTEGER NOT NULL,
    paper_id           TEXT REFERENCES papers(pmid) ON DELETE SET NULL,
    candidate_json     TEXT NOT NULL DEFAULT '{}',
    raw_payload        TEXT NOT NULL DEFAULT '{}',
    dedup_status       TEXT NOT NULL DEFAULT 'unresolved',
    library_status     TEXT,
    created_at         REAL NOT NULL,
    updated_at         REAL NOT NULL,
    FOREIGN KEY(run_id, provider)
        REFERENCES search_provider_runs(run_id, provider) ON DELETE CASCADE,
    UNIQUE(run_id, provider, provider_record_id)
);
CREATE INDEX IF NOT EXISTS idx_search_hits_paper
    ON search_hits(paper_id, run_id);
CREATE INDEX IF NOT EXISTS idx_search_hits_run
    ON search_hits(run_id, provider, original_rank);

CREATE TABLE IF NOT EXISTS dedup_candidates (
    id                    TEXT PRIMARY KEY,
    candidate_key         TEXT NOT NULL,
    search_hit_id         INTEGER REFERENCES search_hits(id) ON DELETE SET NULL,
    existing_paper_id     TEXT NOT NULL REFERENCES papers(pmid) ON DELETE CASCADE,
    resolved_paper_id     TEXT REFERENCES papers(pmid) ON DELETE SET NULL,
    reason                TEXT NOT NULL,
    status                TEXT NOT NULL DEFAULT 'pending',
    candidate_payload     TEXT NOT NULL DEFAULT '{}',
    decided_by            TEXT,
    decision_note         TEXT,
    created_at            REAL NOT NULL,
    updated_at            REAL NOT NULL,
    decided_at            REAL,
    UNIQUE(candidate_key, existing_paper_id)
);
CREATE INDEX IF NOT EXISTS idx_dedup_candidates_status
    ON dedup_candidates(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_dedup_candidates_hit
    ON dedup_candidates(search_hit_id);

CREATE TABLE IF NOT EXISTS dedup_candidate_hits (
    candidate_id  TEXT NOT NULL
        REFERENCES dedup_candidates(id) ON DELETE CASCADE,
    search_hit_id INTEGER NOT NULL
        REFERENCES search_hits(id) ON DELETE CASCADE,
    created_at    REAL NOT NULL,
    PRIMARY KEY(candidate_id, search_hit_id)
);
CREATE INDEX IF NOT EXISTS idx_dedup_candidate_hits_hit
    ON dedup_candidate_hits(search_hit_id, candidate_id);

CREATE TABLE IF NOT EXISTS enrichment_snapshots (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_id       TEXT NOT NULL REFERENCES papers(pmid) ON DELETE CASCADE,
    provider       TEXT NOT NULL,
    external_id    TEXT,
    payload        TEXT NOT NULL,
    applied_fields TEXT NOT NULL DEFAULT '[]',
    fetched_at     REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_enrichment_snapshots_paper
    ON enrichment_snapshots(paper_id, provider, fetched_at DESC);
"""


_CURATION_FIELDS = {
    "stream",
    "triage_tag",
    "pdf_status",
    "pdf_path",
    "pdf_source",
    "notes_status",
}
_UPDATE_FIELDS = _CURATION_FIELDS | {
    "title",
    "authors",
    "journal",
    "year",
    "doi",
    "abstract",
    "raw",
}
_PAPER_SCOPES = {"active", "archived", "all"}
_SCHEMA_VERSION = 3
_RUN_STATUSES = {
    "queued",
    "running",
    "completed",
    "partial",
    "failed",
    "interrupted",
}
_PROVIDER_TERMINAL_STATUSES = {"completed", "failed", "interrupted"}
_DEDUP_STATUSES = {"pending", "same", "different", "conflict"}
_METADATA_COLUMNS = ("title", "authors", "journal", "year", "doi", "abstract")
_METADATA_PRIORITY = {
    "crossref": 0,
    "openalex": 100,
    "europepmc": 200,
    "pubmed": 300,
    "local": 400,
    "user": 400,
}


def _json_dump(value: Any, default: Any) -> str:
    if value is None:
        value = default
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _json_load(value: Any, default: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value) if value not in (None, "") else default
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


def _provider_name(value: object) -> str:
    provider = str(value or "").strip().lower()
    if not provider:
        raise ValueError("provider is required")
    return provider


class Database:
    def __init__(self, path=DB_PATH):
        self.path = str(path)

    def conn(self):
        return sqlite_conn(self.path, foreign_keys=True)

    # ---- schema / migration -----------------------------------------
    def init(self):
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.conn() as c:
            legacy_papers = c.execute(
                "SELECT 1 FROM sqlite_master "
                "WHERE type='table' AND name='papers'"
            ).fetchone()
            current_version = c.execute("PRAGMA user_version").fetchone()[0]
            columns: set[str] = set()
            if legacy_papers:
                columns = {
                    row[1] for row in c.execute("PRAGMA table_info(papers)")
                }
                if "archived_at" not in columns:
                    self._backup_before_archive_migration(c)
                if current_version < _SCHEMA_VERSION:
                    self._backup_before_schema_migration(c, _SCHEMA_VERSION)
                if "archived_at" not in columns:
                    c.execute("ALTER TABLE papers ADD COLUMN archived_at REAL")

            c.executescript(SCHEMA)
            c.executescript(SCHEMA_V3)
            self._ensure_v3_columns(c)
            if current_version < _SCHEMA_VERSION:
                self._backfill_paper_identifiers(c)
                c.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")
            self._mark_interrupted_searches(c)

    @staticmethod
    def _ensure_v3_columns(c: sqlite3.Connection) -> None:
        """Apply additive v3 ledger fields to early Coverage Beta databases."""

        provider_columns = {
            row[1] for row in c.execute(
                "PRAGMA table_info(search_provider_runs)"
            )
        }
        if "request_count" not in provider_columns:
            c.execute(
                "ALTER TABLE search_provider_runs ADD COLUMN "
                "request_count INTEGER NOT NULL DEFAULT 0"
            )
        if "rate_limit_json" not in provider_columns:
            c.execute(
                "ALTER TABLE search_provider_runs ADD COLUMN rate_limit_json TEXT"
            )
        # Early v3 builds kept only one hit pointer on each candidate row.
        # Preserve it while backfilling the additive many-to-many ledger so a
        # repeated provider record remains auditable in every search run.
        c.execute(
            """
            INSERT OR IGNORE INTO dedup_candidate_hits
              (candidate_id,search_hit_id,created_at)
            SELECT id,search_hit_id,created_at FROM dedup_candidates
            WHERE search_hit_id IS NOT NULL
            """
        )

    def _backup_before_archive_migration(
        self, source: sqlite3.Connection
    ) -> Path | None:
        return self._backup_database(source, "evidica_before_schema_v2")

    def _backup_before_schema_migration(
        self, source: sqlite3.Connection, version: int
    ) -> Path | None:
        return self._backup_database(
            source, f"evidica_before_schema_v{version}"
        )

    def _backup_database(
        self, source: sqlite3.Connection, stem: str
    ) -> Path | None:
        """Online-backup an on-disk DB, including committed WAL content."""

        if self.path == ":memory:":
            return None
        db_path = Path(self.path)
        backup_dir = db_path.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        backup_path = backup_dir / f"{stem}_{stamp}.db"
        suffix = 1
        while backup_path.exists():
            backup_path = backup_dir / f"{stem}_{stamp}_{suffix}.db"
            suffix += 1
        destination = sqlite3.connect(str(backup_path))
        try:
            source.backup(destination)
        finally:
            destination.close()
        return backup_path

    def _seed_identifiers(
        self,
        c: sqlite3.Connection,
        local_key: str,
        doi: object,
        raw: object,
        *,
        provider: str | None,
        created_at: float | None = None,
        updated_at: float | None = None,
    ) -> None:
        """The primary pmid/openalex key, the DOI, and any pmcid/openalex_id in
        `raw`. One shape for both the v3 backfill and the insert path."""
        stamps = {"created_at": created_at, "updated_at": updated_at}
        if local_key.isdigit():
            self._insert_identifier(c, local_key, "pmid", local_key,
                                    provider=provider or "pubmed",
                                    is_primary=True, **stamps)
        elif normalize_identifier("openalex", local_key):
            self._insert_identifier(c, local_key, "openalex", local_key,
                                    provider=provider or "openalex",
                                    is_primary=True, **stamps)
        if doi:
            self._insert_identifier(c, local_key, "doi", doi,
                                    provider=provider or None, **stamps)
        if isinstance(raw, dict):
            for key, scheme in (("pmcid", "pmcid"), ("openalex_id", "openalex")):
                if raw.get(key):
                    self._insert_identifier(c, local_key, scheme, raw[key],
                                            provider=provider or None, **stamps)

    def _backfill_paper_identifiers(self, c: sqlite3.Connection) -> None:
        rows = c.execute(
            "SELECT pmid,doi,raw,created_at,updated_at FROM papers "
            "ORDER BY rowid"
        ).fetchall()
        for row in rows:
            raw = _json_load(row["raw"], {})
            provider = (
                str(raw.get("source") or "").strip().lower()
                if isinstance(raw, dict)
                else ""
            )
            created = row["created_at"] or time.time()
            updated = row["updated_at"] or created
            local_key = str(row["pmid"] or "")
            self._seed_identifiers(c, local_key, row["doi"], raw,
                                   provider=provider, created_at=created,
                                   updated_at=updated)

    def _mark_interrupted_searches(self, c: sqlite3.Connection) -> None:
        now = time.time()
        message = "Application restarted before this search finished"
        c.execute(
            "UPDATE search_provider_runs SET status='interrupted', "
            "finished_at=?, latency_ms=CASE WHEN started_at IS NULL THEN NULL "
            "ELSE CAST((? - started_at) * 1000 AS INTEGER) END, "
            "error=COALESCE(NULLIF(error,''), ?) "
            "WHERE status IN ('queued','running')",
            (now, now, message),
        )
        c.execute(
            "UPDATE search_runs SET status='interrupted', finished_at=?, "
            "error=COALESCE(NULLIF(error,''), ?) "
            "WHERE status IN ('queued','running')",
            (now, message),
        )

    # ---- legacy paper writes ----------------------------------------
    def upsert_paper(self, p: Paper):
        """Insert or refresh metadata while preserving curation fields."""

        now = time.time()
        raw = p.raw if isinstance(p.raw, dict) else {}
        with self.conn() as c:
            c.execute(
                """
                INSERT INTO papers
                  (pmid,title,authors,journal,year,doi,abstract,stream,
                   triage_tag,pdf_status,pdf_path,pdf_source,notes_status,
                   raw,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(pmid) DO UPDATE SET
                  title=excluded.title, authors=excluded.authors,
                  journal=excluded.journal, year=excluded.year,
                  doi=excluded.doi, abstract=excluded.abstract,
                  raw=excluded.raw, updated_at=excluded.updated_at,
                  stream=COALESCE(papers.stream, excluded.stream)
                """,
                (
                    p.pmid,
                    p.title,
                    p.authors,
                    p.journal,
                    p.year,
                    p.doi,
                    p.abstract,
                    p.stream,
                    p.triage_tag,
                    p.pdf_status,
                    p.pdf_path,
                    p.pdf_source,
                    p.notes_status,
                    _json_dump(raw, {}),
                    now,
                    now,
                ),
            )
            provider = str(raw.get("source") or "").strip().lower() or None
            local_key = str(p.pmid)
            self._seed_identifiers(c, local_key, p.doi, raw, provider=provider)
            raw_identifiers = raw.get("identifiers")
            if raw_identifiers:
                for identifier in normalize_identifiers(
                    raw_identifiers, provider=provider
                ):
                    self._insert_identifier(
                        c,
                        local_key,
                        identifier.scheme,
                        identifier.value,
                        raw_value=identifier.raw_value,
                        provider=provider,
                    )
            # Imports/manual local rows have no provider source. Mark their
            # non-empty metadata authoritative so a later search refresh cannot
            # silently replace user-verified values.
            if provider is None:
                local_values = {
                    "title": p.title,
                    "authors": p.authors,
                    "journal": p.journal,
                    "year": p.year,
                    "doi": p.doi,
                    "abstract": p.abstract,
                }
                for field_name, value in local_values.items():
                    if self._metadata_value_present(value):
                        c.execute(
                            """
                            INSERT INTO paper_metadata_sources
                              (paper_id,field_name,source,priority,updated_at)
                            VALUES (?,?,'local',?,?)
                            ON CONFLICT(paper_id,field_name) DO UPDATE SET
                              source='local',priority=excluded.priority,
                              updated_at=excluded.updated_at
                            """,
                            (local_key, field_name, _METADATA_PRIORITY["local"], now),
                        )

    @staticmethod
    def new_paper_id() -> str:
        """Create the local id used for records that have no PMID."""

        return f"evd_{uuid.uuid4()}"

    def create_paper_from_candidate(
        self,
        candidate: Any,
        *,
        paper_id: str | None = None,
        stream: str | None = None,
        provider: str | None = None,
    ) -> str:
        """Insert a normalized candidate without changing legacy key semantics.

        A real PMID remains the local key for backward compatibility.  Records
        without a PMID receive an opaque ``evd_<uuid>`` key.
        """

        mapped = self._candidate_mapping(candidate)
        source = provider or mapped.get("provider")
        normalized_ids = normalize_identifiers(
            mapped.get("identifiers"), provider=source
        )
        id_values = {item.scheme: item.value for item in normalized_ids}
        local_id = paper_id or id_values.get("pmid") or self.new_paper_id()
        raw = dict(mapped.get("raw") or {})
        if source:
            raw.setdefault("source", _provider_name(source))
        if mapped.get("identifiers"):
            raw["identifiers"] = mapped["identifiers"]
        authors = mapped.get("authors")
        if isinstance(authors, (list, tuple)):
            authors = ", ".join(
                str(item).strip() for item in authors if str(item).strip()
            )
        self.upsert_paper(
            Paper(
                pmid=local_id,
                title=str(mapped.get("title") or ""),
                authors=str(authors or ""),
                journal=str(mapped.get("journal") or ""),
                year=mapped.get("year"),
                doi=id_values.get("doi") or mapped.get("doi"),
                abstract=str(mapped.get("abstract") or ""),
                stream=stream,
                raw=raw,
            )
        )
        if source:
            self.upsert_candidate_metadata(local_id, mapped, provider=source)
        return local_id

    def update(self, pmid: str, **fields):
        if not fields:
            return
        unknown = set(fields) - _UPDATE_FIELDS
        if unknown:
            raise ValueError(
                f"unsupported paper field(s): {', '.join(sorted(unknown))}"
            )
        if "raw" in fields and not isinstance(fields["raw"], str):
            fields["raw"] = _json_dump(fields["raw"], {})
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{key}=?" for key in fields)
        with self.conn() as c:
            c.execute(
                f"UPDATE papers SET {cols} WHERE pmid=?",
                (*fields.values(), pmid),
            )
            if "doi" in fields and fields["doi"]:
                self._insert_identifier(c, pmid, "doi", fields["doi"])

    def set_archived(self, pmids: Iterable[str], archived: bool) -> int:
        """Archive or restore papers as a reversible local operation."""

        identifiers = list(
            dict.fromkeys(
                str(pmid).strip()
                for pmid in pmids
                if pmid is not None and str(pmid).strip()
            )
        )
        if not identifiers:
            return 0
        archived_at = time.time() if archived else None
        updated = 0
        with self.conn() as c:
            for start in range(0, len(identifiers), 500):
                batch = identifiers[start : start + 500]
                marks = ",".join("?" for _ in batch)
                state_filter = (
                    "archived_at IS NULL"
                    if archived
                    else "archived_at IS NOT NULL"
                )
                result = c.execute(
                    f"UPDATE papers SET archived_at=? "
                    f"WHERE pmid IN ({marks}) AND {state_filter}",
                    (archived_at, *batch),
                )
                updated += result.rowcount
        return updated

    def log(self, pmid: Optional[str], stage: str, message: str):
        with self.conn() as c:
            c.execute(
                "INSERT INTO events (pmid,stage,message,ts) VALUES (?,?,?,?)",
                (pmid, stage, message, time.time()),
            )

    # ---- identity ----------------------------------------------------
    @staticmethod
    def _insert_identifier(
        c: sqlite3.Connection,
        paper_id: str,
        scheme: str,
        value: object,
        *,
        raw_value: str | None = None,
        provider: str | None = None,
        is_primary: bool = False,
        created_at: float | None = None,
        updated_at: float | None = None,
    ) -> dict | None:
        identifier = normalize_identifier(scheme, value, provider=provider)
        if identifier is None:
            return None
        existing = c.execute(
            "SELECT paper_id,provider FROM paper_identifiers "
            "WHERE scheme=? AND normalized_value=?",
            (identifier.scheme, identifier.value),
        ).fetchone()
        if existing and existing["paper_id"] != paper_id:
            return {
                "paper_id": paper_id,
                "scheme": identifier.scheme,
                "value": identifier.value,
                "created": False,
                "conflict_paper_id": existing["paper_id"],
            }
        now = time.time()
        result = c.execute(
            """
            INSERT INTO paper_identifiers
              (paper_id,scheme,normalized_value,raw_value,provider,is_primary,
               created_at,updated_at)
            VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(scheme,normalized_value) DO UPDATE SET
              raw_value=COALESCE(paper_identifiers.raw_value,excluded.raw_value),
              provider=COALESCE(paper_identifiers.provider,excluded.provider),
              is_primary=MAX(paper_identifiers.is_primary,excluded.is_primary),
              updated_at=excluded.updated_at
            """,
            (
                paper_id,
                identifier.scheme,
                identifier.value,
                raw_value or identifier.raw_value,
                str(provider).strip().lower() if provider else None,
                int(bool(is_primary)),
                created_at or now,
                updated_at or now,
            ),
        )
        return {
            "paper_id": paper_id,
            "scheme": identifier.scheme,
            "value": identifier.value,
            "created": result.rowcount > 0 and existing is None,
            "conflict_paper_id": None,
        }

    def register_identifier(
        self,
        paper_id: str,
        scheme: str,
        value: object,
        *,
        provider: str | None = None,
        raw_value: str | None = None,
        is_primary: bool = False,
    ) -> dict | None:
        """Attach an exact id, reporting rather than overwriting conflicts."""

        with self.conn() as c:
            if not c.execute(
                "SELECT 1 FROM papers WHERE pmid=?", (paper_id,)
            ).fetchone():
                raise KeyError(f"unknown paper_id: {paper_id}")
            return self._insert_identifier(
                c,
                paper_id,
                scheme,
                value,
                raw_value=raw_value,
                provider=provider,
                is_primary=is_primary,
            )

    def register_identifiers(
        self,
        paper_id: str,
        identifiers: Mapping[str, object] | Iterable[object],
        *,
        provider: str | None = None,
    ) -> list[dict]:
        outcomes: list[dict] = []
        with self.conn() as c:
            if not c.execute(
                "SELECT 1 FROM papers WHERE pmid=?", (paper_id,)
            ).fetchone():
                raise KeyError(f"unknown paper_id: {paper_id}")
            for identifier in normalize_identifiers(
                identifiers, provider=provider
            ):
                outcome = self._insert_identifier(
                    c,
                    paper_id,
                    identifier.scheme,
                    identifier.value,
                    raw_value=identifier.raw_value,
                    provider=provider,
                )
                if outcome is not None:
                    outcomes.append(outcome)
        return outcomes

    def resolve_identity(
        self,
        identifiers: Mapping[str, object] | Iterable[object],
        *,
        provider: str | None = None,
    ) -> IdentityResolution:
        """Resolve PMID -> DOI -> other exact ids, rejecting disagreements."""

        normalized = normalize_identifiers(identifiers, provider=provider)
        if not normalized:
            return IdentityResolution(None)
        matches: list[tuple[str, str, str]] = []
        with self.conn() as c:
            for identifier in normalized:
                row = c.execute(
                    "SELECT paper_id FROM paper_identifiers "
                    "WHERE scheme=? AND normalized_value=?",
                    (identifier.scheme, identifier.value),
                ).fetchone()
                if row:
                    matches.append(
                        (
                            row["paper_id"],
                            identifier.scheme,
                            identifier.value,
                        )
                    )
        paper_ids = tuple(dict.fromkeys(match[0] for match in matches))
        if not paper_ids:
            return IdentityResolution(None)
        if len(paper_ids) > 1:
            return IdentityResolution(
                None, conflicting_paper_ids=tuple(sorted(paper_ids))
            )
        first = next(match for match in matches if match[0] == paper_ids[0])
        return IdentityResolution(
            paper_id=paper_ids[0],
            matched_scheme=first[1],
            matched_value=first[2],
        )

    def identifiers_for(self, paper_id: str) -> list[dict]:
        with self.conn() as c:
            return [
                {
                    **dict(row),
                    "is_primary": bool(row["is_primary"]),
                    "value": row["normalized_value"],
                }
                for row in c.execute(
                    "SELECT * FROM paper_identifiers WHERE paper_id=? "
                    "ORDER BY CASE scheme WHEN 'pmid' THEN 0 WHEN 'doi' THEN 1 "
                    "WHEN 'pmcid' THEN 2 ELSE 3 END, scheme, normalized_value",
                    (paper_id,),
                ).fetchall()
            ]

    def discovery_provenance_for(self, paper_id: str) -> list[dict]:
        """Compact reproducible discovery trace without provider raw payloads."""
        with self.conn() as c:
            rows = c.execute(
                """SELECT h.id AS search_hit_id,h.run_id,h.provider,
                          h.provider_record_id,h.original_rank,h.dedup_status,
                          h.library_status,h.created_at,spr.query,spr.api_version,
                          spr.status AS provider_status,sr.status AS run_status
                   FROM search_hits h
                   JOIN search_provider_runs spr
                     ON spr.run_id=h.run_id AND spr.provider=h.provider
                   JOIN search_runs sr ON sr.id=h.run_id
                   WHERE h.paper_id=?
                   ORDER BY h.created_at,h.run_id,h.provider,h.original_rank""",
                (paper_id,),
            ).fetchall()
            out = []
            for row in rows:
                item = dict(row)
                decisions = c.execute(
                    """SELECT d.id,d.reason,d.status,d.decided_by,
                              d.decision_note,d.decided_at
                       FROM dedup_candidate_hits dh
                       JOIN dedup_candidates d ON d.id=dh.candidate_id
                       WHERE dh.search_hit_id=?
                       ORDER BY d.created_at,d.id""",
                    (item["search_hit_id"],),
                ).fetchall()
                item["dedup_decisions"] = [dict(value) for value in decisions]
                out.append(item)
        return out

    # ---- paper reads / additive enrichment --------------------------
    def get(self, pmid: str, *, enrich: bool = False) -> Optional[dict]:
        with self.conn() as c:
            row = c.execute(
                "SELECT * FROM papers WHERE pmid=?", (pmid,)
            ).fetchone()
        if not row:
            return None
        paper = dict(row)
        return self.enrich_paper(paper) if enrich else paper

    def queries_for(self, pmid: str) -> list:
        """Search keywords recorded by legacy v1 search provenance."""

        row = self.get(pmid)
        return queries_from_raw(row.get("raw")) if row else []

    def list(
        self,
        *,
        stream=None,
        triage=None,
        pdf_status=None,
        search=None,
        scope="all",
        limit=10000,
        enrich: bool = False,
    ) -> list[dict]:
        """List papers while preserving the legacy row shape by default."""

        if scope not in _PAPER_SCOPES:
            raise ValueError("scope must be one of: active, archived, all")
        query, params = "SELECT * FROM papers WHERE 1=1", []
        if scope == "active":
            query += " AND archived_at IS NULL"
        elif scope == "archived":
            query += " AND archived_at IS NOT NULL"
        if stream:
            query += " AND stream=?"
            params.append(stream)
        if triage:
            query += " AND triage_tag=?"
            params.append(triage)
        if pdf_status:
            query += " AND pdf_status=?"
            params.append(pdf_status)
        if search:
            query += " AND (title LIKE ? OR authors LIKE ?)"
            params += [f"%{search}%", f"%{search}%"]
        query += " ORDER BY year DESC, pmid LIMIT ?"
        params.append(limit)
        with self.conn() as c:
            rows = [dict(row) for row in c.execute(query, params).fetchall()]
        return self.enrich_papers(rows) if enrich else rows

    def enrich_paper(self, paper: Mapping[str, Any]) -> dict:
        rows = self.enrich_papers([paper])
        return rows[0] if rows else dict(paper)

    def enrich_papers(self, papers: Iterable[Mapping[str, Any]]) -> list[dict]:
        """Add identity/provenance fields without overwriting legacy ``pmid``.

        Added keys are ``paper_id``, ``identifiers`` (scheme -> list),
        ``external_pmid``, ``sources``, and ``search_run_ids``.
        """

        rows = [dict(paper) for paper in papers]
        paper_ids = [str(row.get("pmid") or "") for row in rows]
        paper_ids = [paper_id for paper_id in paper_ids if paper_id]
        identifier_map: dict[str, dict[str, list[str]]] = defaultdict(
            lambda: defaultdict(list)
        )
        source_map: dict[str, set[str]] = defaultdict(set)
        run_map: dict[str, set[str]] = defaultdict(set)
        if paper_ids:
            with self.conn() as c:
                for start in range(0, len(paper_ids), 500):
                    batch = paper_ids[start : start + 500]
                    marks = ",".join("?" for _ in batch)
                    for identifier in c.execute(
                        "SELECT paper_id,scheme,normalized_value,provider "
                        f"FROM paper_identifiers WHERE paper_id IN ({marks})",
                        batch,
                    ):
                        values = identifier_map[identifier["paper_id"]][
                            identifier["scheme"]
                        ]
                        if identifier["normalized_value"] not in values:
                            values.append(identifier["normalized_value"])
                        if identifier["provider"]:
                            source_map[identifier["paper_id"]].add(
                                identifier["provider"]
                            )
                    for hit in c.execute(
                        "SELECT paper_id,provider,run_id FROM search_hits "
                        f"WHERE paper_id IN ({marks})",
                        batch,
                    ):
                        source_map[hit["paper_id"]].add(hit["provider"])
                        run_map[hit["paper_id"]].add(hit["run_id"])

        enriched: list[dict] = []
        for row in rows:
            paper_id = str(row.get("pmid") or "")
            raw = _json_load(row.get("raw"), {})
            if isinstance(raw, dict) and raw.get("source"):
                source_map[paper_id].add(str(raw["source"]).strip().lower())
            identifiers = {
                scheme: sorted(values)
                for scheme, values in sorted(identifier_map[paper_id].items())
            }
            enriched_row = {
                **row,
                "paper_id": paper_id,
                "identifiers": identifiers,
                "external_pmid": (
                    identifiers.get("pmid", [None])[0]
                    if identifiers.get("pmid")
                    else None
                ),
                "sources": sorted(source_map[paper_id]),
                "search_run_ids": sorted(run_map[paper_id]),
            }
            enriched.append(enriched_row)
        return enriched

    def provenance_for(self, paper_id: str) -> dict:
        """Compact export helper for source providers and search run ids."""

        paper = self.get(paper_id)
        if not paper:
            raise KeyError(f"unknown paper_id: {paper_id}")
        enriched = self.enrich_paper(paper)
        return {
            "sources": enriched["sources"],
            "run_ids": enriched["search_run_ids"],
        }

    def stats(self) -> dict:
        with self.conn() as c:
            total, active, archived = c.execute(
                "SELECT COUNT(*), "
                "SUM(CASE WHEN archived_at IS NULL THEN 1 ELSE 0 END), "
                "SUM(CASE WHEN archived_at IS NOT NULL THEN 1 ELSE 0 END) "
                "FROM papers"
            ).fetchone()
            by_stream = {
                row[0] or "untagged": row[1]
                for row in c.execute(
                    "SELECT stream,COUNT(*) FROM papers GROUP BY stream"
                )
            }
            by_triage = {
                row[0] or "untriaged": row[1]
                for row in c.execute(
                    "SELECT triage_tag,COUNT(*) FROM papers GROUP BY triage_tag"
                )
            }
            by_pdf = {
                row[0]: row[1]
                for row in c.execute(
                    "SELECT pdf_status,COUNT(*) FROM papers GROUP BY pdf_status"
                )
            }
        return {
            "total": total,
            "active": int(active or 0),
            "archived": int(archived or 0),
            "by_stream": by_stream,
            "by_triage": by_triage,
            "by_pdf": by_pdf,
        }

    # ---- provider-aware metadata merge -------------------------------
    @staticmethod
    def _candidate_mapping(candidate: Any) -> dict[str, Any]:
        if isinstance(candidate, Mapping):
            return dict(candidate)
        converter = getattr(candidate, "to_paper_mapping", None)
        if callable(converter):
            value = converter()
            if isinstance(value, Mapping):
                return dict(value)
        converter = getattr(candidate, "to_dict", None)
        if callable(converter):
            value = converter()
            if isinstance(value, Mapping):
                mapped = dict(value)
                authors = mapped.get("authors")
                if isinstance(authors, (list, tuple)):
                    mapped["authors"] = ", ".join(str(item) for item in authors)
                return mapped
        raise TypeError("candidate must be a mapping or expose to_paper_mapping()")

    @staticmethod
    def _metadata_value_present(value: Any) -> bool:
        return value is not None and (not isinstance(value, str) or bool(value.strip()))

    @staticmethod
    def _incoming_metadata_priority(source: str) -> int:
        return _METADATA_PRIORITY.get(source, 50)

    def upsert_candidate_metadata(
        self,
        paper_id: str,
        candidate: Any,
        *,
        provider: str | None = None,
    ) -> dict:
        """Merge provider metadata deterministically, independent of finish order.

        Non-empty fields follow ``local/user > pubmed > europepmc > openalex``.
        Unknown providers rank below those search databases.  Crossref therefore
        fills empty fields only.  Every exact identifier is registered even when
        a lower-priority metadata value is preserved.
        """

        incoming = self._candidate_mapping(candidate)
        source = _provider_name(provider or incoming.get("provider"))
        priority = self._incoming_metadata_priority(source)
        normalized_ids = normalize_identifiers(
            incoming.get("identifiers"), provider=source
        )
        id_values = {item.scheme: item.value for item in normalized_ids}
        authors = incoming.get("authors")
        if isinstance(authors, (list, tuple)):
            authors = ", ".join(str(item).strip() for item in authors if str(item).strip())
        values = {
            "title": incoming.get("title"),
            "authors": authors,
            "journal": incoming.get("journal"),
            "year": incoming.get("year"),
            "doi": id_values.get("doi") or incoming.get("doi"),
            "abstract": incoming.get("abstract"),
        }
        updated_fields: list[str] = []
        preserved_fields: list[str] = []
        identifier_outcomes: list[dict] = []
        now = time.time()
        with self.conn() as c:
            current = c.execute(
                "SELECT * FROM papers WHERE pmid=?", (paper_id,)
            ).fetchone()
            if not current:
                raise KeyError(f"unknown paper_id: {paper_id}")
            raw = _json_load(current["raw"], {})
            inferred_source = (
                str(raw.get("source") or "").strip().lower()
                if isinstance(raw, dict)
                else ""
            )
            if inferred_source not in _METADATA_PRIORITY:
                inferred_source = "local"
            inferred_priority = _METADATA_PRIORITY[inferred_source]

            existing_sources = {
                row["field_name"]: (row["source"], row["priority"])
                for row in c.execute(
                    "SELECT field_name,source,priority FROM paper_metadata_sources "
                    "WHERE paper_id=?", (paper_id,)
                )
            }
            updates: dict[str, Any] = {}
            for field_name in _METADATA_COLUMNS:
                current_value = current[field_name]
                if self._metadata_value_present(current_value) and field_name not in existing_sources:
                    c.execute(
                        "INSERT OR IGNORE INTO paper_metadata_sources "
                        "(paper_id,field_name,source,priority,updated_at) VALUES (?,?,?,?,?)",
                        (paper_id, field_name, inferred_source, inferred_priority, now),
                    )
                    existing_sources[field_name] = (inferred_source, inferred_priority)
                incoming_value = values[field_name]
                if not self._metadata_value_present(incoming_value):
                    continue
                current_source, current_priority = existing_sources.get(
                    field_name, ("", -1)
                )
                may_update = (
                    not self._metadata_value_present(current_value)
                    or source == current_source
                    or priority > current_priority
                )
                if may_update:
                    updates[field_name] = incoming_value
                    c.execute(
                        """
                        INSERT INTO paper_metadata_sources
                          (paper_id,field_name,source,priority,updated_at)
                        VALUES (?,?,?,?,?)
                        ON CONFLICT(paper_id,field_name) DO UPDATE SET
                          source=excluded.source,priority=excluded.priority,
                          updated_at=excluded.updated_at
                        """,
                        (paper_id, field_name, source, priority, now),
                    )
                    updated_fields.append(field_name)
                else:
                    preserved_fields.append(field_name)
            if updates:
                updates["updated_at"] = now
                assignments = ", ".join(f"{field}=?" for field in updates)
                c.execute(
                    f"UPDATE papers SET {assignments} WHERE pmid=?",
                    (*updates.values(), paper_id),
                )
            for identifier in normalized_ids:
                outcome = self._insert_identifier(
                    c,
                    paper_id,
                    identifier.scheme,
                    identifier.value,
                    raw_value=identifier.raw_value,
                    provider=source,
                )
                if outcome is not None:
                    identifier_outcomes.append(outcome)
        return {
            "paper_id": paper_id,
            "provider": source,
            "updated_fields": sorted(updated_fields),
            "preserved_fields": sorted(preserved_fields),
            "identifier_outcomes": identifier_outcomes,
        }

    def metadata_sources_for(self, paper_id: str) -> dict[str, dict]:
        with self.conn() as c:
            return {
                row["field_name"]: {
                    "source": row["source"],
                    "priority": row["priority"],
                    "updated_at": row["updated_at"],
                }
                for row in c.execute(
                    "SELECT field_name,source,priority,updated_at "
                    "FROM paper_metadata_sources WHERE paper_id=? "
                    "ORDER BY field_name",
                    (paper_id,),
                )
            }

    def mark_metadata_source(
        self,
        paper_id: str,
        fields: Iterable[str],
        *,
        source: str = "local",
    ) -> None:
        """Protect user/local verified fields from later provider refreshes."""

        source = _provider_name(source)
        priority = _METADATA_PRIORITY.get(source, _METADATA_PRIORITY["local"])
        field_names = list(dict.fromkeys(str(field) for field in fields))
        unknown = set(field_names) - set(_METADATA_COLUMNS)
        if unknown:
            raise ValueError(
                f"unsupported metadata field(s): {', '.join(sorted(unknown))}"
            )
        now = time.time()
        with self.conn() as c:
            if not c.execute(
                "SELECT 1 FROM papers WHERE pmid=?", (paper_id,)
            ).fetchone():
                raise KeyError(f"unknown paper_id: {paper_id}")
            for field_name in field_names:
                c.execute(
                    """
                    INSERT INTO paper_metadata_sources
                      (paper_id,field_name,source,priority,updated_at)
                    VALUES (?,?,?,?,?)
                    ON CONFLICT(paper_id,field_name) DO UPDATE SET
                      source=excluded.source,priority=excluded.priority,
                      updated_at=excluded.updated_at
                    """,
                    (paper_id, field_name, source, priority, now),
                )

    # ---- persisted search plans -------------------------------------
    def save_search_plan(
        self,
        *,
        queries: Mapping[str, object] | Iterable[Mapping[str, object]],
        plan_id: str | None = None,
        stream: str | None = None,
        name: str | None = None,
        replace: bool = True,
    ) -> dict:
        """Create/update a plan containing one native query per provider."""

        now = time.time()
        with self.conn() as c:
            if plan_id is None:
                existing = c.execute(
                    "SELECT id FROM search_plans WHERE stream IS ? "
                    "ORDER BY updated_at DESC LIMIT 1",
                    (stream,),
                ).fetchone()
                plan_id = (
                    existing["id"]
                    if existing
                    else f"sp_{uuid.uuid4()}"
                )
            c.execute(
                """
                INSERT INTO search_plans (id,name,stream,created_at,updated_at)
                VALUES (?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                  name=excluded.name,stream=excluded.stream,
                  updated_at=excluded.updated_at
                """,
                (plan_id, name, stream, now, now),
            )
            normalized_queries = self._coerce_plan_queries(queries)
            providers = [item["provider"] for item in normalized_queries]
            for item in normalized_queries:
                c.execute(
                    """
                    INSERT INTO search_plan_queries
                      (plan_id,provider,query,enabled,result_limit,
                       draft_unverified,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?,?)
                    ON CONFLICT(plan_id,provider) DO UPDATE SET
                      query=excluded.query,enabled=excluded.enabled,
                      result_limit=excluded.result_limit,
                      draft_unverified=excluded.draft_unverified,
                      updated_at=excluded.updated_at
                    """,
                    (
                        plan_id,
                        item["provider"],
                        item["query"],
                        int(item["enabled"]),
                        item["result_limit"],
                        int(item["draft_unverified"]),
                        now,
                        now,
                    ),
                )
            if replace:
                if providers:
                    marks = ",".join("?" for _ in providers)
                    c.execute(
                        "DELETE FROM search_plan_queries WHERE plan_id=? "
                        f"AND provider NOT IN ({marks})",
                        (plan_id, *providers),
                    )
                else:
                    c.execute(
                        "DELETE FROM search_plan_queries WHERE plan_id=?",
                        (plan_id,),
                    )
        plan = self.get_search_plan(plan_id=plan_id)
        assert plan is not None
        return plan

    @staticmethod
    def _coerce_plan_queries(
        queries: Mapping[str, object] | Iterable[Mapping[str, object]]
    ) -> list[dict]:
        if isinstance(queries, Mapping):
            items = []
            for provider, value in queries.items():
                if isinstance(value, Mapping):
                    items.append({"provider": provider, **dict(value)})
                else:
                    items.append({"provider": provider, "query": value})
        else:
            items = [dict(item) for item in queries]
        normalized = []
        seen = set()
        for item in items:
            provider = _provider_name(item.get("provider"))
            if provider in seen:
                raise ValueError(f"duplicate provider in search plan: {provider}")
            seen.add(provider)
            result_limit = int(
                item.get("result_limit", item.get("limit", 500))
            )
            if not 1 <= result_limit <= 10000:
                raise ValueError("result_limit must be between 1 and 10000")
            normalized.append(
                {
                    "provider": provider,
                    "query": str(item.get("query") or ""),
                    "enabled": bool(item.get("enabled", True)),
                    "result_limit": result_limit,
                    "draft_unverified": bool(
                        item.get(
                            "draft_unverified",
                            item.get("unverified", False),
                        )
                    ),
                }
            )
        return normalized

    def get_search_plan(
        self,
        *,
        plan_id: str | None = None,
        stream: str | None = None,
    ) -> dict | None:
        with self.conn() as c:
            if plan_id is not None:
                row = c.execute(
                    "SELECT * FROM search_plans WHERE id=?", (plan_id,)
                ).fetchone()
            else:
                row = c.execute(
                    "SELECT * FROM search_plans WHERE stream IS ? "
                    "ORDER BY updated_at DESC LIMIT 1",
                    (stream,),
                ).fetchone()
            if not row:
                return None
            query_rows = c.execute(
                "SELECT * FROM search_plan_queries WHERE plan_id=? "
                "ORDER BY provider",
                (row["id"],),
            ).fetchall()
        plan = dict(row)
        plan["queries"] = [
            {
                **dict(query),
                "enabled": bool(query["enabled"]),
                "draft_unverified": bool(query["draft_unverified"]),
            }
            for query in query_rows
        ]
        return plan

    # ---- search-run ledger ------------------------------------------
    def create_search_run(
        self,
        *,
        plan_id: str | None = None,
        stream: str | None = None,
        provider_queries: (
            Mapping[str, object] | Iterable[Mapping[str, object]] | None
        ) = None,
        run_id: str | None = None,
    ) -> dict:
        run_id = run_id or f"sr_{uuid.uuid4()}"
        if provider_queries is None and plan_id:
            plan = self.get_search_plan(plan_id=plan_id)
            if plan is None:
                raise KeyError(f"unknown search plan: {plan_id}")
            if stream is None:
                stream = plan.get("stream")
            query_items = [
                query for query in plan["queries"] if query["enabled"]
            ]
        else:
            query_items = self._coerce_plan_queries(provider_queries or {})
            query_items = [item for item in query_items if item["enabled"]]
        now = time.time()
        with self.conn() as c:
            c.execute(
                "INSERT INTO search_runs "
                "(id,plan_id,stream,status,created_at) VALUES (?,?,?,?,?)",
                (run_id, plan_id, stream, "queued", now),
            )
            for item in query_items:
                c.execute(
                    """
                    INSERT INTO search_provider_runs
                      (run_id,provider,query,status,requested_limit,created_at)
                    VALUES (?,?,?,?,?,?)
                    """,
                    (
                        run_id,
                        item["provider"],
                        item["query"],
                        "queued",
                        item["result_limit"],
                        now,
                    ),
                )
        result = self.get_search_run(run_id)
        assert result is not None
        return result

    def start_search_run(self, run_id: str) -> dict:
        now = time.time()
        with self.conn() as c:
            result = c.execute(
                "UPDATE search_runs SET status='running', "
                "started_at=COALESCE(started_at,?),finished_at=NULL,error=NULL "
                "WHERE id=? AND status IN ('queued','running')",
                (now, run_id),
            )
            if result.rowcount == 0 and not c.execute(
                "SELECT 1 FROM search_runs WHERE id=?", (run_id,)
            ).fetchone():
                raise KeyError(f"unknown search run: {run_id}")
        run = self.get_search_run(run_id)
        assert run is not None
        return run

    def start_provider_run(
        self,
        run_id: str,
        provider: str,
        *,
        query: str | None = None,
        requested_limit: int | None = None,
        api_version: str | None = None,
    ) -> dict:
        provider = _provider_name(provider)
        now = time.time()
        self.start_search_run(run_id)
        with self.conn() as c:
            c.execute(
                """
                INSERT INTO search_provider_runs
                  (run_id,provider,query,status,requested_limit,api_version,
                   created_at,started_at)
                VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(run_id,provider) DO UPDATE SET
                  query=COALESCE(?,search_provider_runs.query),
                  requested_limit=COALESCE(?,search_provider_runs.requested_limit),
                  api_version=COALESCE(?,search_provider_runs.api_version),
                  status='running',
                  started_at=COALESCE(search_provider_runs.started_at,?),
                  finished_at=NULL,error=NULL
                """,
                (
                    run_id,
                    provider,
                    query or "",
                    "running",
                    requested_limit or 500,
                    api_version,
                    now,
                    now,
                    query,
                    requested_limit,
                    api_version,
                    now,
                ),
            )
            row = c.execute(
                "SELECT * FROM search_provider_runs "
                "WHERE run_id=? AND provider=?",
                (run_id, provider),
            ).fetchone()
        return dict(row)

    def finish_provider_run(
        self,
        run_id: str,
        provider: str,
        *,
        status: str,
        total_available: int | None = None,
        fetched_count: int | None = None,
        raw_hits: int | None = None,
        error: str | None = None,
        api_version: str | None = None,
        request_count: int | None = None,
        rate_limit: Mapping[str, Any] | None = None,
    ) -> dict:
        provider = _provider_name(provider)
        if status not in _PROVIDER_TERMINAL_STATUSES:
            raise ValueError(
                "provider status must be completed, failed, or interrupted"
            )
        now = time.time()
        with self.conn() as c:
            current = c.execute(
                "SELECT * FROM search_provider_runs "
                "WHERE run_id=? AND provider=?",
                (run_id, provider),
            ).fetchone()
            if not current:
                raise KeyError(f"unknown provider run: {run_id}/{provider}")
            if raw_hits is None:
                raw_hits = c.execute(
                    "SELECT COUNT(*) FROM search_hits "
                    "WHERE run_id=? AND provider=?",
                    (run_id, provider),
                ).fetchone()[0]
            if fetched_count is None:
                fetched_count = raw_hits
            started_at = current["started_at"] or current["created_at"] or now
            c.execute(
                """
                UPDATE search_provider_runs SET status=?,total_available=?,
                  fetched_count=?,raw_hits=?,api_version=COALESCE(?,api_version),
                  request_count=COALESCE(?,request_count),
                  rate_limit_json=COALESCE(?,rate_limit_json),
                  latency_ms=?,error=?,finished_at=?
                WHERE run_id=? AND provider=?
                """,
                (
                    status,
                    total_available,
                    max(0, int(fetched_count)),
                    max(0, int(raw_hits)),
                    api_version,
                    (max(0, int(request_count))
                     if request_count is not None else None),
                    (_json_dump(rate_limit, {})
                     if rate_limit is not None else None),
                    max(0, int((now - started_at) * 1000)),
                    error,
                    now,
                    run_id,
                    provider,
                ),
            )
            row = c.execute(
                "SELECT * FROM search_provider_runs "
                "WHERE run_id=? AND provider=?",
                (run_id, provider),
            ).fetchone()
        self.refresh_search_run_counts(run_id)
        return dict(row)

    def record_search_hit(
        self,
        run_id: str,
        provider: str,
        provider_record_id: str,
        *,
        original_rank: int,
        candidate: Mapping[str, Any] | None = None,
        raw_payload: Any = None,
        paper_id: str | None = None,
        dedup_status: str = "unresolved",
        library_status: str | None = None,
    ) -> int:
        provider = _provider_name(provider)
        record_id = str(provider_record_id or "").strip()
        if not record_id:
            raise ValueError("provider_record_id is required")
        if int(original_rank) < 1:
            raise ValueError("original_rank must be at least 1")
        now = time.time()
        with self.conn() as c:
            run = c.execute(
                "SELECT 1 FROM search_runs WHERE id=?", (run_id,)
            ).fetchone()
            if not run:
                raise KeyError(f"unknown search run: {run_id}")
            c.execute(
                """
                INSERT OR IGNORE INTO search_provider_runs
                  (run_id,provider,query,status,requested_limit,created_at)
                VALUES (?,?,?,'running',500,?)
                """,
                (run_id, provider, "", now),
            )
            c.execute(
                """
                INSERT INTO search_hits
                  (run_id,provider,provider_record_id,original_rank,paper_id,
                   candidate_json,raw_payload,dedup_status,library_status,
                   created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(run_id,provider,provider_record_id) DO UPDATE SET
                  original_rank=excluded.original_rank,
                  paper_id=COALESCE(excluded.paper_id,search_hits.paper_id),
                  candidate_json=excluded.candidate_json,
                  raw_payload=excluded.raw_payload,
                  dedup_status=excluded.dedup_status,
                  library_status=COALESCE(
                    excluded.library_status,search_hits.library_status
                  ),
                  updated_at=excluded.updated_at
                """,
                (
                    run_id,
                    provider,
                    record_id,
                    int(original_rank),
                    paper_id,
                    _json_dump(candidate or {}, {}),
                    _json_dump(raw_payload, {}),
                    dedup_status,
                    library_status,
                    now,
                    now,
                ),
            )
            hit_id = c.execute(
                "SELECT id FROM search_hits "
                "WHERE run_id=? AND provider=? AND provider_record_id=?",
                (run_id, provider, record_id),
            ).fetchone()["id"]
            hit_count = c.execute(
                "SELECT COUNT(*) FROM search_hits "
                "WHERE run_id=? AND provider=?",
                (run_id, provider),
            ).fetchone()[0]
            c.execute(
                "UPDATE search_provider_runs SET raw_hits=?,fetched_count=? "
                "WHERE run_id=? AND provider=?",
                (hit_count, hit_count, run_id, provider),
            )
        self.refresh_search_run_counts(run_id)
        return int(hit_id)

    def link_search_hit(
        self,
        hit_id: int,
        paper_id: str,
        *,
        dedup_status: str = "exact",
        library_status: str | None = None,
    ) -> dict:
        now = time.time()
        with self.conn() as c:
            if not c.execute(
                "SELECT 1 FROM papers WHERE pmid=?", (paper_id,)
            ).fetchone():
                raise KeyError(f"unknown paper_id: {paper_id}")
            result = c.execute(
                "UPDATE search_hits SET paper_id=?,dedup_status=?,"
                "library_status=COALESCE(?,library_status),updated_at=? "
                "WHERE id=?",
                (paper_id, dedup_status, library_status, now, hit_id),
            )
            if result.rowcount == 0:
                raise KeyError(f"unknown search hit: {hit_id}")
            row = c.execute(
                "SELECT * FROM search_hits WHERE id=?", (hit_id,)
            ).fetchone()
        self.refresh_search_run_counts(row["run_id"])
        return self._decode_search_hit(row)

    def refresh_search_run_counts(self, run_id: str) -> dict:
        with self.conn() as c:
            if not c.execute(
                "SELECT 1 FROM search_runs WHERE id=?", (run_id,)
            ).fetchone():
                raise KeyError(f"unknown search run: {run_id}")
            provider_raw = c.execute(
                "SELECT COALESCE(SUM(raw_hits),0) FROM search_provider_runs "
                "WHERE run_id=?",
                (run_id,),
            ).fetchone()[0]
            recorded_hits, linked_hits, unique_papers = c.execute(
                """
                SELECT COUNT(*),
                  SUM(CASE WHEN paper_id IS NOT NULL THEN 1 ELSE 0 END),
                  COUNT(DISTINCT paper_id)
                FROM search_hits WHERE run_id=?
                """,
                (run_id,),
            ).fetchone()
            new_papers = c.execute(
                "SELECT COUNT(DISTINCT paper_id) FROM search_hits "
                "WHERE run_id=? AND paper_id IS NOT NULL "
                "AND library_status='new'",
                (run_id,),
            ).fetchone()[0]
            pending = c.execute(
                """
                SELECT COUNT(DISTINCT dh.search_hit_id)
                FROM dedup_candidates d
                JOIN dedup_candidate_hits dh ON dh.candidate_id=d.id
                JOIN search_hits h ON h.id=dh.search_hit_id
                WHERE h.run_id=? AND d.status='pending'
                """,
                (run_id,),
            ).fetchone()[0]
            conflicts = c.execute(
                """
                SELECT COUNT(DISTINCT dh.search_hit_id)
                FROM dedup_candidates d
                JOIN dedup_candidate_hits dh ON dh.candidate_id=d.id
                JOIN search_hits h ON h.id=dh.search_hit_id
                WHERE h.run_id=? AND d.status='conflict'
                """,
                (run_id,),
            ).fetchone()[0]
            raw_hits = max(int(provider_raw or 0), int(recorded_hits or 0))
            linked_hits = int(linked_hits or 0)
            unique_papers = int(unique_papers or 0)
            new_papers = int(new_papers or 0)
            existing_papers = max(0, unique_papers - new_papers)
            collapsed = max(0, linked_hits - unique_papers)
            c.execute(
                """
                UPDATE search_runs SET raw_hits=?,unique_papers=?,
                  collapsed_duplicates=?,pending_review=?,conflicts=?,
                  new_papers=?,existing_papers=? WHERE id=?
                """,
                (
                    raw_hits,
                    unique_papers,
                    collapsed,
                    int(pending),
                    int(conflicts),
                    new_papers,
                    existing_papers,
                    run_id,
                ),
            )
            row = c.execute(
                "SELECT * FROM search_runs WHERE id=?", (run_id,)
            ).fetchone()
        return dict(row)

    def finish_search_run(
        self,
        run_id: str,
        *,
        status: str | None = None,
        error: str | None = None,
    ) -> dict:
        self.refresh_search_run_counts(run_id)
        with self.conn() as c:
            provider_rows = c.execute(
                "SELECT status,error FROM search_provider_runs WHERE run_id=?",
                (run_id,),
            ).fetchall()
            if status is None:
                provider_statuses = [row["status"] for row in provider_rows]
                succeeded = provider_statuses.count("completed")
                unfinished = any(
                    item in {"queued", "running"} for item in provider_statuses
                )
                failed = any(
                    item in {"failed", "interrupted"}
                    for item in provider_statuses
                )
                if unfinished:
                    status = "running"
                elif succeeded and failed:
                    status = "partial"
                elif succeeded:
                    status = "completed"
                elif provider_statuses and all(
                    item == "interrupted" for item in provider_statuses
                ):
                    status = "interrupted"
                else:
                    status = "failed"
            if status not in _RUN_STATUSES:
                raise ValueError(f"unsupported search run status: {status}")
            if error is None:
                errors = [
                    row["error"] for row in provider_rows if row["error"]
                ]
                error = "; ".join(errors) or None
            finished_at = (
                None if status in {"queued", "running"} else time.time()
            )
            c.execute(
                "UPDATE search_runs SET status=?,error=?,finished_at=? "
                "WHERE id=?",
                (status, error, finished_at, run_id),
            )
        run = self.get_search_run(run_id)
        assert run is not None
        return run

    def get_search_run(
        self, run_id: str, *, include_hits: bool = False
    ) -> dict | None:
        with self.conn() as c:
            row = c.execute(
                "SELECT * FROM search_runs WHERE id=?", (run_id,)
            ).fetchone()
            if not row:
                return None
            providers = []
            for provider in c.execute(
                    "SELECT * FROM search_provider_runs WHERE run_id=? "
                    "ORDER BY provider",
                    (run_id,),
                ).fetchall():
                decoded_provider = dict(provider)
                decoded_provider["rate_limit"] = _json_load(
                    decoded_provider.pop("rate_limit_json", None), None
                )
                providers.append(decoded_provider)
            hits = (
                [
                    self._decode_search_hit(hit)
                    for hit in c.execute(
                        "SELECT * FROM search_hits WHERE run_id=? "
                        "ORDER BY provider,original_rank,id",
                        (run_id,),
                    ).fetchall()
                ]
                if include_hits
                else None
            )
            overlap_papers = c.execute(
                """
                SELECT COUNT(*) FROM (
                  SELECT paper_id FROM search_hits
                  WHERE run_id=? AND paper_id IS NOT NULL
                  GROUP BY paper_id
                  HAVING COUNT(DISTINCT provider) > 1
                )
                """,
                (run_id,),
            ).fetchone()[0]
        result = dict(row)
        result["providers"] = providers
        result["overlap_papers"] = int(overlap_papers or 0)
        if include_hits:
            result["hits"] = hits
        return result

    def list_search_runs(
        self,
        *,
        plan_id: str | None = None,
        stream: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict]:
        query = "SELECT id FROM search_runs WHERE 1=1"
        params: list[Any] = []
        if plan_id is not None:
            query += " AND plan_id=?"
            params.append(plan_id)
        if stream is not None:
            query += " AND stream=?"
            params.append(stream)
        if status is not None:
            if status not in _RUN_STATUSES:
                raise ValueError(f"unsupported search run status: {status}")
            query += " AND status=?"
            params.append(status)
        query += " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
        params.append(max(1, min(int(limit), 1000)))
        params.append(max(0, int(offset)))
        with self.conn() as c:
            ids = [
                row["id"] for row in c.execute(query, params).fetchall()
            ]
        return [
            run
            for run_id in ids
            if (run := self.get_search_run(run_id)) is not None
        ]

    @staticmethod
    def _decode_search_hit(row: Mapping[str, Any]) -> dict:
        decoded = dict(row)
        decoded["candidate"] = _json_load(decoded.pop("candidate_json"), {})
        decoded["raw_payload"] = _json_load(
            decoded.get("raw_payload"), {}
        )
        return decoded

    def export_search_run(self, run_id: str) -> dict:
        """Return the full reproducible audit ledger for JSON/CSV rendering."""

        run = self.get_search_run(run_id, include_hits=True)
        if run is None:
            raise KeyError(f"unknown search run: {run_id}")
        hit_ids = [hit["id"] for hit in run["hits"]]
        decisions_by_id: dict[str, dict] = {}
        decision_hit_ids: dict[str, set[int]] = {}
        if hit_ids:
            with self.conn() as c:
                for start in range(0, len(hit_ids), 500):
                    batch = hit_ids[start : start + 500]
                    marks = ",".join("?" for _ in batch)
                    for row in c.execute(
                        "SELECT d.*,dh.search_hit_id AS run_search_hit_id "
                        "FROM dedup_candidates d "
                        "JOIN dedup_candidate_hits dh ON dh.candidate_id=d.id "
                        f"WHERE dh.search_hit_id IN ({marks})",
                        batch,
                    ).fetchall():
                        value = dict(row)
                        run_search_hit_id = int(value.pop("run_search_hit_id"))
                        decoded = self._decode_dedup_candidate(value)
                        decisions_by_id[decoded["id"]] = decoded
                        decision_hit_ids.setdefault(decoded["id"], set()).add(
                            run_search_hit_id)
        for decision_id, decoded in decisions_by_id.items():
            local_hit_ids = sorted(decision_hit_ids.get(decision_id, set()))
            decoded["legacy_search_hit_id"] = decoded.get("search_hit_id")
            decoded["search_hit_ids"] = local_hit_ids
            if local_hit_ids:
                decoded["search_hit_id"] = local_hit_ids[0]
        decisions = sorted(
            decisions_by_id.values(),
            key=lambda item: (item.get("created_at") or 0, item["id"]),
        )
        return {
            "schema_version": _SCHEMA_VERSION,
            "run": run,
            "dedup_decisions": decisions,
        }

    # ---- duplicate review -------------------------------------------
    def suggest_duplicates(
        self,
        candidate: Mapping[str, Any],
        *,
        search_hit_id: int | None = None,
        provider: str | None = None,
        provider_record_id: str | None = None,
        limit: int = 10,
    ) -> list[dict]:
        """Persist deterministic no-id review suggestions.

        Candidates carrying any valid exact identifier are deliberately not
        title-matched; callers must use ``resolve_identity`` for those.
        """

        if normalize_identifiers(
            candidate.get("identifiers"), provider=provider
        ):
            return []
        matches = []
        for existing in self.list(scope="all", limit=100000):
            reason = duplicate_reason(candidate, existing)
            if not reason:
                continue
            item = self._upsert_dedup_candidate(
                candidate,
                existing["pmid"],
                reason=reason,
                status="pending",
                search_hit_id=search_hit_id,
                provider=provider,
                provider_record_id=provider_record_id,
            )
            matches.append(item)
            if len(matches) >= max(1, min(int(limit), 100)):
                break
        return matches

    def record_identity_conflict(
        self,
        candidate: Mapping[str, Any],
        conflicting_paper_ids: Iterable[str],
        *,
        search_hit_id: int | None = None,
        provider: str | None = None,
        provider_record_id: str | None = None,
    ) -> list[dict]:
        """Persist exact-identifier disagreement without auto-merging."""

        results = []
        for paper_id in dict.fromkeys(conflicting_paper_ids):
            results.append(
                self._upsert_dedup_candidate(
                    candidate,
                    paper_id,
                    reason="identifier_conflict",
                    status="conflict",
                    search_hit_id=search_hit_id,
                    provider=provider,
                    provider_record_id=provider_record_id,
                )
            )
        return results

    def _upsert_dedup_candidate(
        self,
        candidate: Mapping[str, Any],
        existing_paper_id: str,
        *,
        reason: str,
        status: str,
        search_hit_id: int | None,
        provider: str | None,
        provider_record_id: str | None,
    ) -> dict:
        if status not in {"pending", "conflict"}:
            raise ValueError("new duplicate candidates must be pending/conflict")
        key = candidate_fingerprint(
            candidate,
            provider=provider,
            provider_record_id=provider_record_id,
        )
        now = time.time()
        candidate_id = f"dc_{uuid.uuid4()}"
        with self.conn() as c:
            if not c.execute(
                "SELECT 1 FROM papers WHERE pmid=?", (existing_paper_id,)
            ).fetchone():
                raise KeyError(f"unknown paper_id: {existing_paper_id}")
            c.execute(
                """
                INSERT INTO dedup_candidates
                  (id,candidate_key,search_hit_id,existing_paper_id,reason,
                   status,candidate_payload,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(candidate_key,existing_paper_id) DO UPDATE SET
                  search_hit_id=COALESCE(
                    dedup_candidates.search_hit_id,excluded.search_hit_id
                  ),
                  candidate_payload=excluded.candidate_payload,
                  updated_at=excluded.updated_at
                """,
                (
                    candidate_id,
                    key,
                    search_hit_id,
                    existing_paper_id,
                    reason,
                    status,
                    _json_dump(candidate, {}),
                    now,
                    now,
                ),
            )
            row = c.execute(
                "SELECT * FROM dedup_candidates "
                "WHERE candidate_key=? AND existing_paper_id=?",
                (key, existing_paper_id),
            ).fetchone()
            if search_hit_id is not None:
                c.execute(
                    "INSERT OR IGNORE INTO dedup_candidate_hits "
                    "(candidate_id,search_hit_id,created_at) VALUES (?,?,?)",
                    (row["id"], search_hit_id, now),
                )
                hit = c.execute(
                    "SELECT run_id FROM search_hits WHERE id=?",
                    (search_hit_id,),
                ).fetchone()
            else:
                hit = None
        if hit:
            self.refresh_search_run_counts(hit["run_id"])
        return self._decode_dedup_candidate(row)

    def list_dedup_candidates(
        self,
        *,
        status: str | None = "pending",
        limit: int = 500,
    ) -> list[dict]:
        query = "SELECT * FROM dedup_candidates"
        params: list[Any] = []
        if status is not None:
            if status not in _DEDUP_STATUSES:
                raise ValueError(f"unsupported dedup status: {status}")
            query += " WHERE status=?"
            params.append(status)
        query += " ORDER BY created_at DESC,id LIMIT ?"
        params.append(max(1, min(int(limit), 5000)))
        with self.conn() as c:
            return [
                self._decode_dedup_candidate(row)
                for row in c.execute(query, params).fetchall()
            ]

    def get_dedup_candidate(self, candidate_id: str) -> dict | None:
        with self.conn() as c:
            row = c.execute(
                "SELECT * FROM dedup_candidates WHERE id=?",
                (candidate_id,),
            ).fetchone()
        return self._decode_dedup_candidate(row) if row else None

    def resolve_dedup_candidate(
        self,
        candidate_id: str,
        decision: str,
        *,
        resolved_paper_id: str | None = None,
        decided_by: str | None = None,
        note: str | None = None,
    ) -> dict:
        """Resolve every fuzzy match for one incoming candidate atomically.

        ``same`` marks the selected pair same and its sibling matches different.
        ``different`` marks all sibling matches different and links every known
        hit to the one newly created paper. Repeating the same decision is
        idempotent.
        """

        if decision not in {"same", "different"}:
            raise ValueError("decision must be same or different")
        now = time.time()
        with self.conn() as c:
            current = c.execute(
                "SELECT * FROM dedup_candidates WHERE id=?",
                (candidate_id,),
            ).fetchone()
            if not current:
                raise KeyError(f"unknown dedup candidate: {candidate_id}")
            if current["status"] == "conflict":
                raise ValueError("identifier conflicts require identifier correction")
            if current["status"] in {"same", "different"}:
                if current["status"] != decision:
                    raise ValueError("dedup candidate has already been decided")
                return self._decode_dedup_candidate(current)
            group = c.execute(
                "SELECT * FROM dedup_candidates WHERE candidate_key=? "
                "ORDER BY created_at,id",
                (current["candidate_key"],),
            ).fetchall()
            if any(row["status"] in {"same", "different"} for row in group):
                raise ValueError("duplicate candidate group has already been decided")
            target = resolved_paper_id
            if decision == "same":
                target = target or current["existing_paper_id"]
            if target and not c.execute(
                "SELECT 1 FROM papers WHERE pmid=?", (target,)
            ).fetchone():
                raise KeyError(f"unknown resolved paper_id: {target}")
            for member in group:
                member_decision = (
                    "same" if decision == "same" and member["id"] == candidate_id
                    else "different"
                )
                c.execute(
                    """
                    UPDATE dedup_candidates SET status=?,resolved_paper_id=?,
                      decided_by=?,decision_note=?,decided_at=?,updated_at=?
                    WHERE id=?
                    """,
                    (member_decision, target, decided_by, note,
                     now, now, member["id"]),
                )
            hit_ids = [row["search_hit_id"] for row in c.execute(
                """
                SELECT DISTINCT dh.search_hit_id
                FROM dedup_candidate_hits dh
                JOIN dedup_candidates d ON d.id=dh.candidate_id
                WHERE d.candidate_key=?
                ORDER BY dh.search_hit_id
                """,
                (current["candidate_key"],),
            ).fetchall()]
            run_ids: set[str] = set()
            for hit_id in hit_ids:
                hit = c.execute(
                    "SELECT run_id FROM search_hits WHERE id=?", (hit_id,)
                ).fetchone()
                if hit:
                    run_ids.add(hit["run_id"])
                if target:
                    library_status = "new"
                    if decision == "same":
                        target_created_in_run = c.execute(
                            "SELECT 1 FROM search_hits WHERE run_id=? "
                            "AND paper_id=? AND library_status='new' LIMIT 1",
                            (hit["run_id"], target),
                        ).fetchone() if hit else None
                        library_status = (
                            "new" if target_created_in_run else "existing"
                        )
                    c.execute(
                        "UPDATE search_hits SET paper_id=?,dedup_status=?,"
                        "library_status=COALESCE(library_status,?),updated_at=? "
                        "WHERE id=?",
                        (target, f"review_{decision}",
                         library_status, now, hit_id),
                    )
            row = c.execute(
                "SELECT * FROM dedup_candidates WHERE id=?",
                (candidate_id,),
            ).fetchone()
        for run_id in run_ids:
            self.refresh_search_run_counts(run_id)
        return self._decode_dedup_candidate(row)

    @staticmethod
    def _decode_dedup_candidate(row: Mapping[str, Any]) -> dict:
        decoded = dict(row)
        decoded["candidate"] = _json_load(
            decoded.pop("candidate_payload"), {}
        )
        return decoded

    # ---- metadata enrichment audit ----------------------------------
    def record_enrichment_snapshot(
        self,
        paper_id: str,
        provider: str,
        payload: Any,
        *,
        external_id: str | None = None,
        applied_fields: Iterable[str] = (),
        fetched_at: float | None = None,
    ) -> dict:
        provider = _provider_name(provider)
        with self.conn() as c:
            if not c.execute(
                "SELECT 1 FROM papers WHERE pmid=?", (paper_id,)
            ).fetchone():
                raise KeyError(f"unknown paper_id: {paper_id}")
            result = c.execute(
                """
                INSERT INTO enrichment_snapshots
                  (paper_id,provider,external_id,payload,applied_fields,fetched_at)
                VALUES (?,?,?,?,?,?)
                """,
                (
                    paper_id,
                    provider,
                    external_id,
                    _json_dump(payload, {}),
                    _json_dump(sorted(set(applied_fields)), []),
                    fetched_at or time.time(),
                ),
            )
            row = c.execute(
                "SELECT * FROM enrichment_snapshots WHERE id=?",
                (result.lastrowid,),
            ).fetchone()
        return self._decode_enrichment_snapshot(row)

    def list_enrichment_snapshots(
        self,
        paper_id: str,
        *,
        provider: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        query = "SELECT * FROM enrichment_snapshots WHERE paper_id=?"
        params: list[Any] = [paper_id]
        if provider:
            query += " AND provider=?"
            params.append(_provider_name(provider))
        query += " ORDER BY fetched_at DESC,id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 1000)))
        with self.conn() as c:
            return [
                self._decode_enrichment_snapshot(row)
                for row in c.execute(query, params).fetchall()
            ]

    @staticmethod
    def _decode_enrichment_snapshot(row: Mapping[str, Any]) -> dict:
        decoded = dict(row)
        decoded["payload"] = _json_load(decoded["payload"], {})
        decoded["applied_fields"] = _json_load(
            decoded["applied_fields"], []
        )
        return decoded
