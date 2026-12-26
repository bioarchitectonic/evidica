"""Durable plain-text manuscript drafts and auditable citation snapshots."""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import time
import uuid

from .util import sqlite_conn
from datetime import datetime
from pathlib import Path
from typing import Any

from .stages.cite import STYLES, _parse_authors, cite


class RevisionConflict(RuntimeError):
    def __init__(self, current: dict):
        super().__init__("The manuscript changed in another window.")
        self.current = current


_SCHEMA = """
CREATE TABLE IF NOT EXISTS manuscripts (
    id             TEXT PRIMARY KEY,
    title          TEXT NOT NULL,
    body           TEXT NOT NULL,
    citation_style TEXT NOT NULL,
    revision       INTEGER NOT NULL DEFAULT 0,
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS manuscript_references (
    manuscript_id      TEXT NOT NULL,
    pmid               TEXT NOT NULL,
    sort_order         INTEGER NOT NULL,
    inline_snapshot    TEXT NOT NULL,
    reference_snapshot TEXT NOT NULL,
    paper_snapshot     TEXT NOT NULL,
    created_at         REAL NOT NULL,
    removed_at         REAL,
    PRIMARY KEY(manuscript_id,pmid)
);
CREATE INDEX IF NOT EXISTS idx_manuscript_reference_order
    ON manuscript_references(manuscript_id,sort_order);
CREATE TABLE IF NOT EXISTS citation_evidence (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    manuscript_id       TEXT NOT NULL,
    pmid                TEXT NOT NULL,
    passage_id          INTEGER,
    quote_snapshot      TEXT NOT NULL,
    page_snapshot       INTEGER,
    section_snapshot    TEXT,
    document_sha256     TEXT,
    boxes_snapshot      TEXT NOT NULL DEFAULT '[]',
    created_at          REAL NOT NULL,
    UNIQUE(manuscript_id,pmid,passage_id)
);
CREATE TABLE IF NOT EXISTS manuscript_sources (
    source_id          TEXT PRIMARY KEY,
    manuscript_id      TEXT NOT NULL DEFAULT 'main',
    filename           TEXT NOT NULL,
    stored_path        TEXT NOT NULL,
    sha256             TEXT NOT NULL UNIQUE,
    title              TEXT NOT NULL DEFAULT '',
    authors            TEXT NOT NULL DEFAULT '',
    year               INTEGER,
    journal            TEXT NOT NULL DEFAULT '',
    doi                TEXT,
    detected_pmid      TEXT,
    metadata_confirmed INTEGER NOT NULL DEFAULT 0,
    linked_pmid        TEXT,
    archived_at        REAL,
    created_at         REAL NOT NULL,
    updated_at         REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_manuscript_sources_scope
    ON manuscript_sources(manuscript_id,archived_at,created_at);
CREATE INDEX IF NOT EXISTS idx_manuscript_sources_link
    ON manuscript_sources(linked_pmid);
"""

_EVIDENCE_CHAIN_SCHEMA = """
CREATE TABLE IF NOT EXISTS evidence_groups (
    id                    TEXT PRIMARY KEY,
    manuscript_id         TEXT NOT NULL,
    label                 TEXT NOT NULL DEFAULT '',
    current_version       INTEGER NOT NULL DEFAULT 1,
    status                TEXT NOT NULL DEFAULT 'draft'
                              CHECK(status IN ('draft','reviewed','needs_review','archived')),
    anchor_status         TEXT NOT NULL DEFAULT 'anchored'
                              CHECK(anchor_status IN ('anchored','missing','ambiguous')),
    anchor_start          INTEGER NOT NULL,
    anchor_end            INTEGER NOT NULL,
    citation_status       TEXT NOT NULL DEFAULT 'none'
                              CHECK(citation_status IN ('none','normal','sync_needed')),
    citation_start        INTEGER,
    citation_end          INTEGER,
    citation_text         TEXT,
    citation_body_revision INTEGER,
    review_basis_hash     TEXT,
    reviewed_at           REAL,
    reviewed_by           TEXT,
    archived_at           REAL,
    created_at            REAL NOT NULL,
    updated_at            REAL NOT NULL,
    FOREIGN KEY(manuscript_id) REFERENCES manuscripts(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_evidence_groups_manuscript
    ON evidence_groups(manuscript_id,archived_at,created_at);

CREATE TABLE IF NOT EXISTS evidence_group_versions (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id            TEXT NOT NULL,
    version_number      INTEGER NOT NULL,
    claim_text          TEXT NOT NULL,
    claim_hash          TEXT NOT NULL,
    anchor_start        INTEGER NOT NULL,
    anchor_end          INTEGER NOT NULL,
    anchor_prefix       TEXT NOT NULL DEFAULT '',
    anchor_suffix       TEXT NOT NULL DEFAULT '',
    manuscript_revision INTEGER NOT NULL,
    body_hash           TEXT NOT NULL,
    reason              TEXT NOT NULL DEFAULT 'created',
    actor_name          TEXT NOT NULL,
    actor_role          TEXT NOT NULL,
    created_at          REAL NOT NULL,
    FOREIGN KEY(group_id) REFERENCES evidence_groups(id) ON DELETE CASCADE,
    UNIQUE(group_id,version_number)
);
CREATE INDEX IF NOT EXISTS idx_evidence_group_versions_group
    ON evidence_group_versions(group_id,version_number DESC);

CREATE TABLE IF NOT EXISTS passage_search_runs (
    id                TEXT PRIMARY KEY,
    group_id          TEXT NOT NULL,
    version_number    INTEGER NOT NULL,
    query             TEXT NOT NULL,
    algorithm         TEXT NOT NULL DEFAULT 'bm25-v1',
    result_limit      INTEGER NOT NULL,
    results_json      TEXT NOT NULL,
    actor_name        TEXT NOT NULL,
    actor_role        TEXT NOT NULL,
    created_at        REAL NOT NULL,
    FOREIGN KEY(group_id) REFERENCES evidence_groups(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_passage_search_runs_group
    ON passage_search_runs(group_id,created_at DESC);

CREATE TABLE IF NOT EXISTS evidence_snapshots (
    id                       TEXT PRIMARY KEY,
    source_id                TEXT NOT NULL,
    passage_id               INTEGER,
    quote_snapshot           TEXT NOT NULL,
    page_snapshot            INTEGER,
    section_snapshot         TEXT,
    document_sha256          TEXT NOT NULL,
    boxes_snapshot           TEXT NOT NULL DEFAULT '[]',
    page_width               REAL,
    page_height              REAL,
    paper_snapshot           TEXT NOT NULL,
    identifiers_snapshot     TEXT NOT NULL DEFAULT '[]',
    provenance_snapshot      TEXT NOT NULL DEFAULT '[]',
    passage_search_run_id    TEXT,
    search_rank              INTEGER,
    search_score             REAL,
    actor_name               TEXT NOT NULL,
    actor_role               TEXT NOT NULL,
    created_at               REAL NOT NULL,
    FOREIGN KEY(passage_search_run_id) REFERENCES passage_search_runs(id)
);
CREATE INDEX IF NOT EXISTS idx_evidence_snapshots_source
    ON evidence_snapshots(source_id,passage_id);

CREATE TABLE IF NOT EXISTS evidence_links (
    id                 TEXT PRIMARY KEY,
    group_id           TEXT NOT NULL,
    snapshot_id        TEXT NOT NULL,
    evidence_role      TEXT NOT NULL,
    note               TEXT NOT NULL DEFAULT '',
    added_by            TEXT NOT NULL,
    added_role          TEXT NOT NULL,
    created_at          REAL NOT NULL,
    updated_at          REAL NOT NULL,
    removed_at          REAL,
    FOREIGN KEY(group_id) REFERENCES evidence_groups(id) ON DELETE CASCADE,
    FOREIGN KEY(snapshot_id) REFERENCES evidence_snapshots(id),
    UNIQUE(group_id,snapshot_id)
);
CREATE INDEX IF NOT EXISTS idx_evidence_links_group
    ON evidence_links(group_id,removed_at,created_at);

CREATE TABLE IF NOT EXISTS evidence_events (
    id                  TEXT PRIMARY KEY,
    manuscript_id       TEXT NOT NULL,
    group_id             TEXT,
    event_type           TEXT NOT NULL,
    event_json           TEXT NOT NULL,
    actor_name           TEXT NOT NULL,
    actor_role           TEXT NOT NULL,
    previous_event_hash  TEXT NOT NULL DEFAULT '',
    event_hash           TEXT NOT NULL,
    created_at           REAL NOT NULL,
    FOREIGN KEY(manuscript_id) REFERENCES manuscripts(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_evidence_events_manuscript
    ON evidence_events(manuscript_id,created_at,id);
CREATE INDEX IF NOT EXISTS idx_evidence_events_group
    ON evidence_events(group_id,created_at,id);

CREATE TRIGGER IF NOT EXISTS evidence_events_no_update
BEFORE UPDATE ON evidence_events BEGIN
    SELECT RAISE(ABORT,'evidence_events are append-only');
END;
CREATE TRIGGER IF NOT EXISTS evidence_events_no_delete
BEFORE DELETE ON evidence_events BEGIN
    SELECT RAISE(ABORT,'evidence_events are append-only');
END;
CREATE TRIGGER IF NOT EXISTS evidence_snapshots_no_update
BEFORE UPDATE ON evidence_snapshots BEGIN
    SELECT RAISE(ABORT,'evidence snapshots are immutable');
END;
CREATE TRIGGER IF NOT EXISTS evidence_snapshots_no_delete
BEFORE DELETE ON evidence_snapshots BEGIN
    SELECT RAISE(ABORT,'evidence snapshots are immutable');
END;
CREATE TRIGGER IF NOT EXISTS evidence_group_versions_no_update
BEFORE UPDATE ON evidence_group_versions BEGIN
    SELECT RAISE(ABORT,'evidence group versions are immutable');
END;
CREATE TRIGGER IF NOT EXISTS evidence_group_versions_no_delete
BEFORE DELETE ON evidence_group_versions BEGIN
    SELECT RAISE(ABORT,'evidence group versions are immutable');
END;
"""

_MANUSCRIPT_SCHEMA_VERSION = 2


_SOURCE_FIELDS = {
    "title", "authors", "year", "journal", "doi", "detected_pmid",
    "metadata_confirmed",
}


def _clean_source_id(value: str) -> str:
    source_id = str(value or "").strip().lower()
    if not re.fullmatch(r"direct:[0-9a-f]{64}", source_id):
        raise ValueError("Direct Source ID must be direct:<sha256>.")
    return source_id


def _clean_hash(value: str) -> str:
    digest = str(value or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("SHA-256 must contain 64 hexadecimal characters.")
    return digest


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _clean_year(value: Any) -> int | None:
    if value in (None, "", "n.d.", "n.d"):
        return None
    try:
        year = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Year must be a four-digit year or blank.") from exc
    if year < 1000 or year > 9999:
        raise ValueError("Year must be a four-digit year or blank.")
    return year


def _clean_doi(value: Any) -> str | None:
    doi = str(value or "").strip()
    doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi\s*:\s*)", "", doi,
                 flags=re.I).strip()
    return doi or None


def _author_label(paper: dict) -> str:
    authors, has_etal = _parse_authors(paper.get("authors"))
    if not authors:
        title = (paper.get("title") or "Untitled").strip()
        return re.sub(r"\s+", " ", title[:36]).rstrip(" .")
    if len(authors) == 1 and not has_etal:
        return authors[0][0]
    if len(authors) == 2 and not has_etal:
        return f"{authors[0][0]} & {authors[1][0]}"
    return f"{authors[0][0]} et al."


def inline_citation(paper: dict, style: str = "apa") -> str:
    label = _author_label(paper)
    year = str(paper.get("year") or "n.d.")
    if style == "mla":
        return f"({label})"
    if style == "bibtex":
        key = re.sub(r"[^a-z0-9]", "", label.lower().split()[0]) + (
            str(paper.get("year")) if paper.get("year") else "")
        return f"\\cite{{{key or 'ref'}}}"
    if style in {"chicago", "harvard"}:
        return f"({label} {year})"
    return f"({label}, {year})"

def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def body_sha256(body: str) -> str:
    return hashlib.sha256(str(body or "").encode("utf-8")).hexdigest()


def append_evidence_event(
    c: sqlite3.Connection,
    *,
    manuscript_id: str,
    group_id: str | None,
    event_type: str,
    payload: dict,
    actor_name: str,
    actor_role: str,
    created_at: float | None = None,
) -> dict:
    """Append one tamper-evident event inside the caller's transaction."""
    when = float(created_at or time.time())
    previous = c.execute(
        """SELECT event_hash,created_at FROM evidence_events
           WHERE manuscript_id=? ORDER BY created_at DESC,id DESC LIMIT 1""",
        (manuscript_id,),
    ).fetchone()
    previous_hash = str(previous[0]) if previous else ""
    # The chain is read back in created_at order. A clock that repeats a value
    # or steps back, or a request that read the clock before another request
    # wrote, must not put this event before the current head.
    if previous and when <= previous[1]:
        when = math.nextafter(previous[1], math.inf)
    event_id = f"evt_{uuid.uuid4().hex}"
    event_payload = {
        "id": event_id,
        "manuscript_id": manuscript_id,
        "group_id": group_id,
        "event_type": event_type,
        "payload": payload,
        "actor_name": actor_name,
        "actor_role": actor_role,
        "created_at": when,
    }
    event_json = canonical_json(event_payload)
    event_hash = hashlib.sha256(
        (previous_hash + event_json).encode("utf-8")
    ).hexdigest()
    c.execute(
        """INSERT INTO evidence_events
           (id,manuscript_id,group_id,event_type,event_json,actor_name,
            actor_role,previous_event_hash,event_hash,created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (event_id, manuscript_id, group_id, event_type, event_json,
         actor_name, actor_role, previous_hash, event_hash, when),
    )
    return {
        **event_payload,
        "previous_event_hash": previous_hash,
        "event_hash": event_hash,
    }


class ManuscriptStore:
    """Canonical drafts live outside evidica.db, so Library reset cannot erase them."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.init()

    def conn(self):
        return sqlite_conn(self.path)

    def init(self) -> None:
        path = Path(self.path)
        if path.exists():
            with sqlite3.connect(self.path, timeout=30) as probe:
                current_version = int(probe.execute("PRAGMA user_version").fetchone()[0])
                table_count = int(probe.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
                ).fetchone()[0])
            if current_version < _MANUSCRIPT_SCHEMA_VERSION and table_count:
                self._backup_before_schema_v2()
        with self.conn() as c:
            c.executescript(_SCHEMA)
            c.executescript(_EVIDENCE_CHAIN_SCHEMA)
            reference_columns = {
                row[1] for row in c.execute("PRAGMA table_info(manuscript_references)")
            }
            if "removed_at" not in reference_columns:
                c.execute("ALTER TABLE manuscript_references ADD COLUMN removed_at REAL")
            c.execute(f"PRAGMA user_version={_MANUSCRIPT_SCHEMA_VERSION}")

    def _backup_before_schema_v2(self) -> Path:
        source = Path(self.path)
        backup_dir = source.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        target = backup_dir / f"evidica_manuscripts_before_schema_v2_{stamp}.db"
        suffix = 1
        while target.exists():
            target = backup_dir / (
                f"evidica_manuscripts_before_schema_v2_{stamp}_{suffix}.db")
            suffix += 1
        with sqlite3.connect(self.path, timeout=30) as source_conn:
            with sqlite3.connect(str(target), timeout=30) as backup_conn:
                source_conn.backup(backup_conn)
        return target

    def _ensure(self, manuscript_id: str) -> None:
        now = time.time()
        with self.conn() as c:
            c.execute(
                """INSERT OR IGNORE INTO manuscripts
                   (id,title,body,citation_style,revision,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (manuscript_id, "Untitled manuscript", "", "apa", 0, now, now),
            )

    def get(self, manuscript_id: str = "main") -> dict:
        self._ensure(manuscript_id)
        with self.conn() as c:
            row = c.execute("SELECT * FROM manuscripts WHERE id=?",
                            (manuscript_id,)).fetchone()
        out = dict(row)
        out["references"] = self.references(manuscript_id)
        return out

    def save(self, *, title: str, body: str, citation_style: str = "apa",
             expected_revision: int | None = None,
             manuscript_id: str = "main") -> dict:
        self._ensure(manuscript_id)
        style = citation_style if citation_style in STYLES else "apa"
        now = time.time()
        with self.conn() as c:
            current = c.execute(
                "SELECT revision,citation_style FROM manuscripts WHERE id=?",
                (manuscript_id,),
            ).fetchone()
            revision = int(current["revision"])
            style_changed = str(current["citation_style"] or "apa") != style
            if expected_revision is not None and int(expected_revision) != revision:
                raise RevisionConflict(self.get(manuscript_id))
            c.execute(
                """UPDATE manuscripts SET title=?,body=?,citation_style=?,
                   revision=?,updated_at=? WHERE id=?""",
                (title[:300], body, style, revision + 1, now, manuscript_id),
            )
            if style_changed:
                c.execute(
                    """UPDATE evidence_groups
                       SET citation_status=CASE WHEN COALESCE(citation_text,'')=''
                                                THEN 'none' ELSE 'sync_needed' END,
                           status=CASE WHEN status='archived' THEN status
                                       WHEN COALESCE(citation_text,'')='' THEN status
                                       ELSE 'needs_review' END,
                           review_basis_hash=NULL,reviewed_at=NULL,reviewed_by=NULL,
                           updated_at=? WHERE manuscript_id=?""",
                    (now, manuscript_id),
                )
            self._reconcile_evidence_groups(
                c, manuscript_id, body, revision + 1, now)
        return self.get(manuscript_id)

    @staticmethod
    def _find_occurrences(body: str, needle: str) -> list[int]:
        if not needle:
            return []
        starts: list[int] = []
        offset = 0
        while True:
            found = body.find(needle, offset)
            if found < 0:
                break
            starts.append(found)
            offset = found + 1
        return starts

    def _reconcile_evidence_groups(
        self,
        c: sqlite3.Connection,
        manuscript_id: str,
        body: str,
        revision: int,
        now: float,
    ) -> None:
        """Relocate exact anchors only; ambiguity and drift require a human."""
        rows = c.execute(
            """SELECT g.*,v.claim_text
               FROM evidence_groups g
               JOIN evidence_group_versions v
                 ON v.group_id=g.id AND v.version_number=g.current_version
               WHERE g.manuscript_id=? AND g.archived_at IS NULL""",
            (manuscript_id,),
        ).fetchall()
        for row in rows:
            group = dict(row)
            claim = group["claim_text"]
            start, end = int(group["anchor_start"]), int(group["anchor_end"])
            anchor_status = "anchored"
            if body[start:end] != claim:
                occurrences = self._find_occurrences(body, claim)
                if len(occurrences) == 1:
                    start = occurrences[0]
                    end = start + len(claim)
                elif not occurrences:
                    anchor_status = "missing"
                else:
                    anchor_status = "ambiguous"

            citation_status = str(group.get("citation_status") or "none")
            citation_start = group.get("citation_start")
            citation_end = group.get("citation_end")
            citation_text = group.get("citation_text") or ""
            if citation_text:
                cstart = int(citation_start or 0)
                cend = int(citation_end or cstart)
                if body[cstart:cend] != citation_text:
                    # A managed cluster is anchored immediately after its claim.
                    # Relocate only with that structural relationship; a global
                    # exact-string search could steal an identical citation from
                    # another Evidence Group and hide a manual edit.
                    expected_start = end
                    expected_end = expected_start + len(citation_text)
                    if (anchor_status == "anchored"
                            and body[expected_start:expected_end] == citation_text):
                        citation_start = expected_start
                        citation_end = expected_end
                        citation_status = "normal"
                    else:
                        citation_status = "sync_needed"

            drifted = (anchor_status != "anchored"
                       or citation_status == "sync_needed")
            status = str(group["status"])
            if drifted and status != "archived":
                status = "needs_review"
            review_basis_hash = None if drifted else group.get("review_basis_hash")
            reviewed_at = None if drifted else group.get("reviewed_at")
            reviewed_by = None if drifted else group.get("reviewed_by")
            c.execute(
                """UPDATE evidence_groups
                   SET anchor_status=?,anchor_start=?,anchor_end=?,
                       citation_status=?,citation_start=?,citation_end=?,
                       status=?,review_basis_hash=?,reviewed_at=?,reviewed_by=?,
                       citation_body_revision=?,updated_at=?
                   WHERE id=?""",
                (anchor_status, start, end, citation_status, citation_start,
                 citation_end, status, review_basis_hash, reviewed_at,
                 reviewed_by, revision if citation_text else None, now,
                 group["id"]),
            )

    @staticmethod
    def _source_dict(row: sqlite3.Row | dict | None) -> dict | None:
        if row is None:
            return None
        out = dict(row)
        out["metadata_confirmed"] = bool(out.get("metadata_confirmed"))
        out["archived"] = out.get("archived_at") is not None
        out["source_kind"] = "direct"
        return out

    def register_source(self, *, sha256: str, filename: str, stored_path: str | Path,
                        suggestions: dict | None = None,
                        manuscript_id: str = "main") -> tuple[dict, bool]:
        """Register one immutable, content-addressed direct PDF.

        The SHA-256 is the identity boundary. Re-registering identical bytes
        returns the existing row without changing its metadata, archive state,
        link, or original audit timestamps.
        """
        digest = _clean_hash(sha256)
        source_id = _clean_source_id(f"direct:{digest}")
        existing = self.get_source(source_id)
        if existing:
            # A content-addressed PDF may be re-uploaded after the app folder
            # has moved (for example, an iCloud relocation). Repair only a
            # stale path and only after verifying that the new file still has
            # the source's immutable SHA-256 identity. Citation metadata,
            # archive/link state, filename, and created_at remain untouched.
            old_path = Path(existing["stored_path"])
            replacement = Path(stored_path)
            if not old_path.is_file() and replacement.is_file():
                try:
                    replacement_matches = _file_sha256(replacement) == digest
                except OSError:
                    replacement_matches = False
                if replacement_matches:
                    with self.conn() as c:
                        c.execute(
                            """UPDATE manuscript_sources
                               SET stored_path=?,updated_at=?
                               WHERE source_id=? AND stored_path=?""",
                            (str(replacement), time.time(), source_id,
                             existing["stored_path"]),
                        )
                    existing = self.get_source(source_id) or existing
            return existing, False

        suggested = suggestions or {}
        year = _clean_year(suggested.get("year"))
        detected_pmid = str(suggested.get("detected_pmid") or "").strip() or None
        if detected_pmid and not detected_pmid.isdigit():
            detected_pmid = None
        now = time.time()
        with self.conn() as c:
            cur = c.execute(
                """INSERT OR IGNORE INTO manuscript_sources
                   (source_id,manuscript_id,filename,stored_path,sha256,title,
                    authors,year,journal,doi,detected_pmid,metadata_confirmed,
                    linked_pmid,archived_at,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (source_id, manuscript_id, str(filename or "PDF source")[:512],
                 str(stored_path), digest,
                 str(suggested.get("title") or "")[:1000],
                 str(suggested.get("authors") or "")[:4000], year,
                 str(suggested.get("journal") or "")[:500],
                 _clean_doi(suggested.get("doi")), detected_pmid, 0, None,
                 None, now, now),
            )
            created = bool(cur.rowcount)
        # A simultaneous identical registration can win the INSERT OR IGNORE.
        source = self.get_source(source_id)
        if source is None:  # pragma: no cover - defensive against disk failure
            raise RuntimeError("Direct PDF source could not be registered.")
        return source, created

    def get_source(self, source_id: str) -> dict | None:
        try:
            source_id = _clean_source_id(source_id)
        except ValueError:
            return None
        with self.conn() as c:
            row = c.execute(
                "SELECT * FROM manuscript_sources WHERE source_id=?", (source_id,),
            ).fetchone()
        return self._source_dict(row)

    def list_sources(self, scope: str = "active", search: str | None = None,
                     include_linked: bool = True,
                     manuscript_id: str = "main") -> list[dict]:
        if scope not in {"active", "archived", "all"}:
            raise ValueError("Source scope must be active, archived, or all.")
        where = ["manuscript_id=?"]
        args: list[Any] = [manuscript_id]
        if scope == "active":
            where.append("archived_at IS NULL")
        elif scope == "archived":
            where.append("archived_at IS NOT NULL")
        if not include_linked:
            where.append("linked_pmid IS NULL")
        if search:
            needle = f"%{str(search).strip()}%"
            where.append(
                "(filename LIKE ? OR title LIKE ? OR authors LIKE ? OR journal LIKE ? "
                "OR COALESCE(doi,'') LIKE ? OR COALESCE(detected_pmid,'') LIKE ?)"
            )
            args.extend([needle] * 6)
        sql = ("SELECT * FROM manuscript_sources WHERE " + " AND ".join(where)
               + " ORDER BY created_at DESC,source_id")
        with self.conn() as c:
            rows = c.execute(sql, args).fetchall()
        return [self._source_dict(row) for row in rows]

    def update_source(self, source_id: str, **changes: Any) -> dict | None:
        """Update user-reviewable metadata without changing PDF identity fields."""
        source_id = _clean_source_id(source_id)
        unknown = set(changes) - _SOURCE_FIELDS
        if unknown:
            raise ValueError(f"Unsupported Direct Source fields: {', '.join(sorted(unknown))}")
        current = self.get_source(source_id)
        if current is None:
            return None
        if not changes:
            return current

        cleaned: dict[str, Any] = {}
        for key, value in changes.items():
            if key == "year":
                cleaned[key] = _clean_year(value)
            elif key == "doi":
                cleaned[key] = _clean_doi(value)
            elif key == "detected_pmid":
                detected = str(value or "").strip() or None
                if detected and not detected.isdigit():
                    raise ValueError("Detected PMID must contain digits only.")
                cleaned[key] = detected
            elif key == "metadata_confirmed":
                cleaned[key] = 1 if bool(value) else 0
            else:
                limits = {"title": 1000, "authors": 4000, "journal": 500}
                cleaned[key] = str(value or "").strip()[:limits[key]]

        merged = dict(current)
        merged.update(cleaned)
        if bool(merged.get("metadata_confirmed")):
            if not str(merged.get("title") or "").strip():
                raise ValueError("Title is required before confirming metadata.")
            if not str(merged.get("authors") or "").strip():
                raise ValueError("Authors are required before confirming metadata.")

        assignments = ",".join(f"{field}=?" for field in cleaned)
        values = list(cleaned.values())
        values.extend([time.time(), source_id])
        with self.conn() as c:
            c.execute(
                f"UPDATE manuscript_sources SET {assignments},updated_at=? WHERE source_id=?",
                values,
            )
        return self.get_source(source_id)

    def archive_sources(self, source_ids: list[str], archived: bool) -> list[dict]:
        normalized = list(dict.fromkeys(_clean_source_id(x) for x in source_ids))
        if not normalized:
            return []
        current = {source_id: self.get_source(source_id) for source_id in normalized}
        targets = [source_id for source_id, item in current.items()
                   if item is not None and bool(item.get("archived_at")) != bool(archived)]
        if not targets:
            return []
        placeholders = ",".join("?" for _ in targets)
        now = time.time()
        archived_at = now if archived else None
        with self.conn() as c:
            c.execute(
                f"UPDATE manuscript_sources SET archived_at=?,updated_at=? "
                f"WHERE source_id IN ({placeholders})",
                [archived_at, now, *targets],
            )
        found = {source_id: item for source_id in targets
                 if (item := self.get_source(source_id)) is not None}
        return [found[source_id] for source_id in targets if source_id in found]

    def link_source(self, source_id: str, pmid: str) -> dict | None:
        source_id = _clean_source_id(source_id)
        canonical_pmid = str(pmid or "").strip()
        if not canonical_pmid:
            raise ValueError("A Library paper ID is required to link this source.")
        with self.conn() as c:
            cur = c.execute(
                """UPDATE manuscript_sources SET linked_pmid=?,updated_at=?
                   WHERE source_id=?""",
                (canonical_pmid, time.time(), source_id),
            )
        return self.get_source(source_id) if cur.rowcount else None

    def source_as_paper(self, source_id: str) -> dict | None:
        """Return citation/search metadata in the legacy paper-shaped contract."""
        source = self.get_source(source_id)
        if source is None:
            return None
        return {
            "pmid": source["source_id"],
            "source_id": source["source_id"],
            "source_kind": "direct",
            "title": source.get("title") or source.get("filename") or "Untitled PDF",
            "authors": source.get("authors") or "",
            "journal": source.get("journal") or "",
            "year": source.get("year"),
            "doi": source.get("doi"),
            "abstract": "",
            "metadata_confirmed": source.get("metadata_confirmed", False),
            "detected_pmid": source.get("detected_pmid"),
            "linked_pmid": source.get("linked_pmid"),
        }

    def references(self, manuscript_id: str = "main") -> list[dict]:
        with self.conn() as c:
            rows = c.execute(
                """SELECT * FROM manuscript_references WHERE manuscript_id=?
                   AND removed_at IS NULL
                   ORDER BY sort_order""", (manuscript_id,)).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["paper"] = json.loads(item.pop("paper_snapshot") or "{}")
            out.append(item)
        return out

    def register_reference(self, paper: dict, evidence: dict | None = None,
                           manuscript_id: str = "main") -> dict:
        manuscript = self.get(manuscript_id)
        style = manuscript.get("citation_style") or "apa"
        inline = inline_citation(paper, style)
        reference = cite(paper, style)
        snapshot = {k: paper.get(k) for k in
                    ("pmid", "source_id", "source_kind", "title", "authors",
                     "journal", "year", "doi", "canonical_pmid")}
        now = time.time()
        with self.conn() as c:
            existing = c.execute(
                """SELECT sort_order,inline_snapshot,reference_snapshot,removed_at
                   FROM manuscript_references WHERE manuscript_id=? AND pmid=?""",
                (manuscript_id, paper["pmid"]),
            ).fetchone()
            if existing:
                if existing[3] is not None:
                    order = int(c.execute(
                        """SELECT COALESCE(MAX(sort_order),0)+1
                           FROM manuscript_references
                           WHERE manuscript_id=? AND removed_at IS NULL""",
                        (manuscript_id,),
                    ).fetchone()[0])
                    c.execute(
                        """UPDATE manuscript_references
                           SET sort_order=?,removed_at=NULL
                           WHERE manuscript_id=? AND pmid=?""",
                        (order, manuscript_id, paper["pmid"]),
                    )
                else:
                    order = int(existing[0])
                inline, reference = existing[1], existing[2]
            else:
                order = int(c.execute(
                    """SELECT COALESCE(MAX(sort_order),0)+1 FROM manuscript_references
                       WHERE manuscript_id=? AND removed_at IS NULL""",
                    (manuscript_id,)).fetchone()[0])
                c.execute(
                    """INSERT INTO manuscript_references
                       (manuscript_id,pmid,sort_order,inline_snapshot,
                        reference_snapshot,paper_snapshot,created_at)
                       VALUES (?,?,?,?,?,?,?)""",
                    (manuscript_id, paper["pmid"], order, inline, reference,
                     json.dumps(snapshot), now),
                )
            if evidence:
                c.execute(
                    """INSERT OR IGNORE INTO citation_evidence
                       (manuscript_id,pmid,passage_id,quote_snapshot,page_snapshot,
                        section_snapshot,document_sha256,boxes_snapshot,created_at)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (manuscript_id, paper["pmid"], evidence.get("id"),
                     evidence.get("text") or "", evidence.get("page"),
                     evidence.get("section") or "", evidence.get("document_sha256") or "",
                     json.dumps(evidence.get("boxes") or []), now),
                )
        return {"pmid": paper["pmid"], "sort_order": order,
                "inline": inline, "reference": reference,
                "references": self.references(manuscript_id)}

    def remove_reference(self, pmid: str, manuscript_id: str = "main") -> bool:
        """Hide a reference without deleting its citation/evidence audit trail."""
        with self.conn() as c:
            cur = c.execute(
                """UPDATE manuscript_references SET removed_at=?
                   WHERE manuscript_id=? AND pmid=? AND removed_at IS NULL""",
                (time.time(), manuscript_id, pmid),
            )
            rows = c.execute(
                """SELECT pmid FROM manuscript_references WHERE manuscript_id=?
                   AND removed_at IS NULL
                   ORDER BY sort_order""", (manuscript_id,)).fetchall()
            for order, row in enumerate(rows, 1):
                c.execute(
                    """UPDATE manuscript_references SET sort_order=?
                       WHERE manuscript_id=? AND pmid=?""",
                    (order, manuscript_id, row[0]),
                )
        return bool(cur.rowcount)
