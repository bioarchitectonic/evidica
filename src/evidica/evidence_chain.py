"""Claim-centric Evidence Chain storage, citation transactions, and audit export."""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

from . import __version__
from .manuscript import (ManuscriptStore, RevisionConflict, append_evidence_event,
                         body_sha256, canonical_json, inline_citation)
from .stages.cite import cite

EXPORT_FORMAT = "evidica-evidence-chain-v1"
EXPORT_JSON = "evidence-chain.json"
EXPORT_MANIFEST = "manifest.sha256"
EVIDENCE_ROLES = (
    "Direct support",
    "Background",
    "Methodological support",
    "Contrasting evidence",
    "Limitation",
    "Definition",
    "Unclassified",
)
ACTOR_ROLES = ("Author", "Coauthor", "Reviewer", "Curator")
GROUP_STATUSES = ("draft", "reviewed", "needs_review", "archived")


def chain_errors(events) -> tuple[list[dict], str]:
    """Recompute the hash chain over events in chain order.

    Returns the errors and the head hash. The one place this rule is checked:
    the store and `evidica verify` both call it."""
    previous = ""
    errors = []
    for index, event in enumerate(events):
        expected = hashlib.sha256(
            (previous + str(event["event_json"])).encode("utf-8")
        ).hexdigest()
        if str(event["previous_event_hash"]) != previous:
            errors.append({"index": index, "id": event["id"],
                           "error": "previous_hash_mismatch"})
        if str(event["event_hash"]) != expected:
            errors.append({"index": index, "id": event["id"],
                           "error": "event_hash_mismatch"})
        previous = str(event["event_hash"])
    return errors, previous


class EvidenceChainError(ValueError):
    code = "evidence_chain_error"


class EvidenceChainConflict(EvidenceChainError):
    code = "evidence_chain_conflict"


class EvidenceChainNotFound(EvidenceChainError):
    code = "evidence_chain_not_found"


class EvidenceChainStore:
    """Durable claim/evidence graph sharing the Manuscript SQLite transaction."""

    def __init__(self, manuscripts: ManuscriptStore):
        self.manuscripts = manuscripts

    @staticmethod
    def actor(name: str | None, role: str | None) -> tuple[str, str]:
        actor_name = str(name or "Local user").strip()[:200] or "Local user"
        actor_role = str(role or "Author").strip()
        if actor_role not in ACTOR_ROLES:
            actor_role = "Author"
        return actor_name, actor_role

    @staticmethod
    def _json(value: Any, default: Any) -> Any:
        try:
            decoded = json.loads(value or "")
        except (TypeError, ValueError):
            return default
        return decoded

    @staticmethod
    def _require_revision(c: sqlite3.Connection, manuscript_id: str,
                          expected_revision: int | None) -> sqlite3.Row:
        manuscript = c.execute(
            "SELECT * FROM manuscripts WHERE id=?", (manuscript_id,)
        ).fetchone()
        if manuscript is None:
            raise EvidenceChainNotFound("Manuscript not found.")
        if expected_revision is None or int(expected_revision) != int(manuscript["revision"]):
            raise RevisionConflict(dict(manuscript))
        return manuscript

    @staticmethod
    def _require_group(c: sqlite3.Connection, group_id: str,
                       manuscript_id: str = "main") -> sqlite3.Row:
        group = c.execute(
            "SELECT * FROM evidence_groups WHERE id=? AND manuscript_id=?",
            (group_id, manuscript_id),
        ).fetchone()
        if group is None:
            raise EvidenceChainNotFound("Evidence Group not found.")
        return group

    @staticmethod
    def _selection(body: str, start: int, end: int) -> tuple[int, int, str]:
        try:
            start, end = int(start), int(end)
        except (TypeError, ValueError) as exc:
            raise EvidenceChainError("Selection offsets must be integers.") from exc
        if start < 0 or end < start or end > len(body):
            raise EvidenceChainError("Selection is outside the current manuscript.")
        raw = body[start:end]
        left = len(raw) - len(raw.lstrip())
        right = len(raw) - len(raw.rstrip())
        start += left
        end -= right
        claim = body[start:end]
        if len(claim) < 8 or len(claim) > 2000:
            raise EvidenceChainError("Select between 8 and 2,000 characters.")
        return start, end, claim

    @staticmethod
    def _context(body: str, start: int, end: int) -> tuple[str, str]:
        return body[max(0, start - 80):start], body[end:min(len(body), end + 80)]

    def create_group(self, *, start: int, end: int, expected_revision: int,
                     label: str = "", manuscript_id: str = "main",
                     actor_name: str = "", actor_role: str = "Author") -> dict:
        self.manuscripts._ensure(manuscript_id)
        actor_name, actor_role = self.actor(actor_name, actor_role)
        now = time.time()
        group_id = f"eg_{uuid.uuid4().hex}"
        with self.manuscripts.conn() as c:
            manuscript = self._require_revision(c, manuscript_id, expected_revision)
            body = str(manuscript["body"] or "")
            start, end, claim = self._selection(body, start, end)
            prefix, suffix = self._context(body, start, end)
            resolved_label = str(label or "").strip()[:160] or claim[:80]
            c.execute(
                """INSERT INTO evidence_groups
                   (id,manuscript_id,label,current_version,status,anchor_status,
                    anchor_start,anchor_end,citation_status,created_at,updated_at)
                   VALUES (?,?,?,1,'draft','anchored',?,?,'none',?,?)""",
                (group_id, manuscript_id, resolved_label, start, end, now, now),
            )
            c.execute(
                """INSERT INTO evidence_group_versions
                   (group_id,version_number,claim_text,claim_hash,anchor_start,
                    anchor_end,anchor_prefix,anchor_suffix,manuscript_revision,
                    body_hash,reason,actor_name,actor_role,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (group_id, 1, claim, body_sha256(claim), start, end, prefix,
                 suffix, int(manuscript["revision"]), body_sha256(body),
                 "created", actor_name, actor_role, now),
            )
            append_evidence_event(
                c, manuscript_id=manuscript_id, group_id=group_id,
                event_type="group_created",
                payload={"version": 1, "claim_hash": body_sha256(claim),
                         "anchor_start": start, "anchor_end": end},
                actor_name=actor_name, actor_role=actor_role, created_at=now)
        return self.get_group(group_id)

    def _versions(self, c: sqlite3.Connection, group_id: str) -> list[dict]:
        return [dict(row) for row in c.execute(
            """SELECT * FROM evidence_group_versions WHERE group_id=?
               ORDER BY version_number""", (group_id,)).fetchall()]

    def _links(self, c: sqlite3.Connection, group_id: str,
               current_hashes: dict[str, str] | None = None) -> list[dict]:
        rows = c.execute(
            """SELECT l.*,s.*,
                      l.id AS link_id,l.created_at AS link_created_at,
                      l.updated_at AS link_updated_at
               FROM evidence_links l
               JOIN evidence_snapshots s ON s.id=l.snapshot_id
               WHERE l.group_id=? AND l.removed_at IS NULL
               ORDER BY l.created_at,l.id""", (group_id,)).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["id"] = item.pop("link_id")
            item["created_at"] = item.pop("link_created_at")
            item["updated_at"] = item.pop("link_updated_at")
            item["quote"] = item.pop("quote_snapshot")
            item["page"] = item.pop("page_snapshot")
            item["section"] = item.pop("section_snapshot")
            item["boxes"] = self._json(item.pop("boxes_snapshot"), [])
            item["paper"] = self._json(item.pop("paper_snapshot"), {})
            item["identifiers"] = self._json(item.pop("identifiers_snapshot"), [])
            item["provenance"] = self._json(item.pop("provenance_snapshot"), [])
            if current_hashes is None:
                item["source_status"] = "not_checked"
            else:
                current = current_hashes.get(item["source_id"])
                if current is None:
                    item["source_status"] = "unavailable"
                elif current != item.get("document_sha256"):
                    item["source_status"] = "changed"
                else:
                    item["source_status"] = "current"
            out.append(item)
        return out

    def _group_payload(self, c: sqlite3.Connection, row: sqlite3.Row,
                       current_hashes: dict[str, str] | None = None,
                       include_versions: bool = False) -> dict:
        group = dict(row)
        version = c.execute(
            """SELECT * FROM evidence_group_versions
               WHERE group_id=? AND version_number=?""",
            (group["id"], group["current_version"]),
        ).fetchone()
        group["claim"] = dict(version) if version else None
        group["evidence"] = self._links(c, group["id"], current_hashes)
        if include_versions:
            group["versions"] = self._versions(c, group["id"])
        source_warnings = [item for item in group["evidence"]
                           if item["source_status"] in {"changed", "unavailable"}]
        reasons = []
        if group["anchor_status"] != "anchored":
            reasons.append(f"anchor_{group['anchor_status']}")
        if group["citation_status"] == "sync_needed":
            reasons.append("citation_sync_needed")
        if not group["evidence"]:
            reasons.append("no_evidence")
        if any(item["evidence_role"] == "Unclassified" for item in group["evidence"]):
            reasons.append("unclassified_evidence")
        if source_warnings:
            reasons.append("source_file_changed")
        group["review_blockers"] = reasons
        group["effective_status"] = (
            "needs_review" if source_warnings and group["status"] == "reviewed"
            else group["status"])
        group["reviewable"] = not reasons and group["status"] != "archived"
        return group

    def list_groups(self, *, manuscript_id: str = "main", include_archived: bool = False,
                    current_hashes: dict[str, str] | None = None) -> list[dict]:
        self.manuscripts._ensure(manuscript_id)
        where = "manuscript_id=?" if include_archived else (
            "manuscript_id=? AND archived_at IS NULL")
        with self.manuscripts.conn() as c:
            rows = c.execute(
                f"SELECT * FROM evidence_groups WHERE {where} ORDER BY created_at,id",
                (manuscript_id,),
            ).fetchall()
            return [self._group_payload(c, row, current_hashes) for row in rows]

    def get_group(self, group_id: str, *, manuscript_id: str = "main",
                  current_hashes: dict[str, str] | None = None,
                  include_versions: bool = True) -> dict:
        with self.manuscripts.conn() as c:
            row = self._require_group(c, group_id, manuscript_id)
            return self._group_payload(c, row, current_hashes, include_versions)

    def update_group(self, group_id: str, *, expected_revision: int,
                     label: str | None = None, archived: bool | None = None,
                     manuscript_id: str = "main", actor_name: str = "",
                     actor_role: str = "Author") -> dict:
        actor_name, actor_role = self.actor(actor_name, actor_role)
        now = time.time()
        with self.manuscripts.conn() as c:
            self._require_revision(c, manuscript_id, expected_revision)
            self._require_group(c, group_id, manuscript_id)
            changes, payload = [], {}
            if label is not None:
                clean_label = str(label).strip()[:160]
                if not clean_label:
                    raise EvidenceChainError("Evidence Group label cannot be blank.")
                changes.append(("label", clean_label))
                payload["label"] = clean_label
            if archived is not None:
                changes.extend([
                    ("archived_at", now if archived else None),
                    ("status", "archived" if archived else "draft"),
                ])
                payload["archived"] = bool(archived)
            if changes:
                assignments = ",".join(f"{name}=?" for name, _ in changes)
                c.execute(
                    f"UPDATE evidence_groups SET {assignments},updated_at=? WHERE id=?",
                    [*[value for _, value in changes], now, group_id],
                )
                append_evidence_event(
                    c, manuscript_id=manuscript_id, group_id=group_id,
                    event_type="group_updated", payload=payload,
                    actor_name=actor_name, actor_role=actor_role, created_at=now)
        return self.get_group(group_id)

    def record_search(self, group_id: str, *, query: str, results: list[dict],
                      result_limit: int, expected_revision: int,
                      manuscript_id: str = "main", actor_name: str = "",
                      actor_role: str = "Author") -> dict:
        actor_name, actor_role = self.actor(actor_name, actor_role)
        clean_query = str(query or "").strip()
        if len(clean_query) < 2:
            raise EvidenceChainError("Evidence search query is too short.")
        result_limit = min(max(int(result_limit), 1), 20)
        allowed = (
            "id", "source_id", "source_kind", "pmid", "title", "authors",
            "journal", "year", "doi", "page", "passage_order", "section",
            "text", "document_sha256", "boxes", "page_width", "page_height",
            "rank", "relevance", "strength", "matched_terms",
        )
        compact_results = [{key: item.get(key) for key in allowed}
                           for item in results[:result_limit]]
        run_id = f"psr_{uuid.uuid4().hex}"
        now = time.time()
        with self.manuscripts.conn() as c:
            self._require_revision(c, manuscript_id, expected_revision)
            group = self._require_group(c, group_id, manuscript_id)
            if group["archived_at"] is not None:
                raise EvidenceChainConflict("Archived Evidence Groups cannot be searched.")
            if group["anchor_status"] != "anchored":
                raise EvidenceChainConflict(
                    "This claim sentence is not in the manuscript. Paste it back, "
                    "or select it and choose Relink to selected text, then search again.")
            c.execute(
                """INSERT INTO passage_search_runs
                   (id,group_id,version_number,query,algorithm,result_limit,
                    results_json,actor_name,actor_role,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (run_id, group_id, int(group["current_version"]), clean_query,
                 "bm25-v1", result_limit, canonical_json(compact_results),
                 actor_name, actor_role, now),
            )
        return {"id": run_id, "group_id": group_id,
                "version_number": int(group["current_version"]),
                "query": clean_query, "algorithm": "bm25-v1",
                "result_limit": result_limit, "results": compact_results,
                "created_at": now}

    @staticmethod
    def _ensure_managed_citation(c: sqlite3.Connection, manuscript: sqlite3.Row,
                                 paper: dict, passage: dict) -> dict:
        manuscript_id = str(manuscript["id"])
        source_id = str(paper.get("source_id") or paper.get("pmid") or "")
        if not source_id:
            raise EvidenceChainError("Evidence source ID is missing.")
        style = str(manuscript["citation_style"] or "apa")
        inline = inline_citation(paper, style)
        reference = cite(paper, style)
        snapshot = {key: paper.get(key) for key in (
            "pmid", "source_id", "source_kind", "title", "authors", "journal",
            "year", "doi", "canonical_pmid")}
        now = time.time()
        existing = c.execute(
            """SELECT sort_order,inline_snapshot,reference_snapshot,removed_at
               FROM manuscript_references WHERE manuscript_id=? AND pmid=?""",
            (manuscript_id, source_id),
        ).fetchone()
        if existing:
            inline, reference = str(existing[1]), str(existing[2])
            if existing[3] is not None:
                order = int(c.execute(
                    """SELECT COALESCE(MAX(sort_order),0)+1
                       FROM manuscript_references
                       WHERE manuscript_id=? AND removed_at IS NULL""",
                    (manuscript_id,),
                ).fetchone()[0])
                c.execute(
                    """UPDATE manuscript_references SET sort_order=?,removed_at=NULL
                       WHERE manuscript_id=? AND pmid=?""",
                    (order, manuscript_id, source_id),
                )
        else:
            order = int(c.execute(
                """SELECT COALESCE(MAX(sort_order),0)+1 FROM manuscript_references
                   WHERE manuscript_id=? AND removed_at IS NULL""",
                (manuscript_id,),
            ).fetchone()[0])
            c.execute(
                """INSERT INTO manuscript_references
                   (manuscript_id,pmid,sort_order,inline_snapshot,
                    reference_snapshot,paper_snapshot,created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (manuscript_id, source_id, order, inline, reference,
                 canonical_json(snapshot), now),
            )
        c.execute(
            """INSERT OR IGNORE INTO citation_evidence
               (manuscript_id,pmid,passage_id,quote_snapshot,page_snapshot,
                section_snapshot,document_sha256,boxes_snapshot,created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (manuscript_id, source_id, passage.get("id"),
             passage.get("text_original") or passage.get("text") or "",
             passage.get("page"), passage.get("section") or "",
             passage.get("document_sha256") or "",
             canonical_json(passage.get("boxes") or []), now),
        )
        return {"source_id": source_id, "inline": inline, "reference": reference}

    @staticmethod
    def _citation_cluster(inlines: list[str], style: str) -> str:
        values = [str(value or "").strip() for value in inlines
                  if str(value or "").strip()]
        if not values:
            return ""
        if style == "bibtex":
            keys = []
            for value in values:
                if value.startswith("\\cite{") and value.endswith("}"):
                    keys.extend(key.strip() for key in value[6:-1].split(",") if key.strip())
                else:
                    keys.append(value)
            return "\\cite{" + ",".join(dict.fromkeys(keys)) + "}"
        tokens = [value[1:-1] if value.startswith("(") and value.endswith(")") else value
                  for value in values]
        return "(" + "; ".join(tokens) + ")"

    def _cluster_for_group(self, c: sqlite3.Connection, group_id: str,
                           style: str) -> str:
        rows = c.execute(
            """SELECT s.source_id,s.paper_snapshot
               FROM evidence_links l
               JOIN evidence_snapshots s ON s.id=l.snapshot_id
               WHERE l.group_id=? AND l.removed_at IS NULL
               GROUP BY s.source_id
               ORDER BY MIN(l.created_at),s.source_id""",
            (group_id,),
        ).fetchall()
        inlines = [inline_citation(self._json(row["paper_snapshot"], {}), style)
                   for row in rows]
        return self._citation_cluster(inlines, style)

    @staticmethod
    def _citation_segment(body: str, position: int, cluster: str) -> str:
        if not cluster:
            return ""
        prefix = "" if position == 0 or body[position - 1].isspace() else " "
        following = body[position:position + 1]
        suffix = "" if (not following or following.isspace()
                         or following in ".,;:!?)]}") else " "
        return prefix + cluster + suffix

    @staticmethod
    def _replace_cluster(body: str, group: sqlite3.Row | dict,
                         cluster: str) -> tuple[str, int | None, int | None, str, bool]:
        old = str(group.get("citation_text") or "") if isinstance(group, dict) else str(group["citation_text"] or "")
        anchor_end = int(group.get("anchor_end") if isinstance(group, dict) else group["anchor_end"])
        if old:
            start = int(group.get("citation_start") if isinstance(group, dict) else group["citation_start"])
            end = int(group.get("citation_end") if isinstance(group, dict) else group["citation_end"])
            if body[start:end] != old:
                raise EvidenceChainConflict(
                    "Managed citation was edited. Select it and use Repair citation cluster.")
            segment = EvidenceChainStore._citation_segment(body[:start] + body[end:],
                                                             start, cluster)
            updated = body[:start] + segment + body[end:]
            return updated, (start if segment else None), (
                start + len(segment) if segment else None), segment, updated != body
        segment = EvidenceChainStore._citation_segment(body, anchor_end, cluster)
        updated = body[:anchor_end] + segment + body[anchor_end:]
        return updated, (anchor_end if segment else None), (
            anchor_end + len(segment) if segment else None), segment, updated != body

    def add_evidence(self, group_id: str, *, search_run_id: str,
                     passage: dict, paper: dict, identifiers: list[dict],
                     provenance: list[dict], evidence_role: str, note: str,
                     expected_revision: int, manuscript_id: str = "main",
                     actor_name: str = "", actor_role: str = "Author") -> dict:
        if evidence_role not in EVIDENCE_ROLES:
            raise EvidenceChainError("Choose a supported evidence role.")
        actor_name, actor_role = self.actor(actor_name, actor_role)
        source_id = str(passage.get("source_id") or passage.get("pmid") or "")
        passage_id = int(passage.get("id"))
        now = time.time()
        snapshot_id = f"esn_{uuid.uuid4().hex}"
        link_id = f"eln_{uuid.uuid4().hex}"
        with self.manuscripts.conn() as c:
            manuscript = self._require_revision(c, manuscript_id, expected_revision)
            group_row = self._require_group(c, group_id, manuscript_id)
            group = dict(group_row)
            if group["archived_at"] is not None:
                raise EvidenceChainConflict("Archived Evidence Groups cannot accept evidence.")
            if group["anchor_status"] != "anchored":
                raise EvidenceChainConflict(
                    "This claim sentence is not in the manuscript. Paste it back, "
                    "or select it and choose Relink to selected text, then attach evidence.")
            if group["citation_status"] == "sync_needed":
                raise EvidenceChainConflict(
                    "Repair the managed citation before changing this Evidence Group.")
            run = c.execute(
                "SELECT * FROM passage_search_runs WHERE id=? AND group_id=?",
                (search_run_id, group_id),
            ).fetchone()
            if run is None or int(run["version_number"]) != int(group["current_version"]):
                raise EvidenceChainConflict("Run Find Evidence again for the current claim version.")
            result = next((item for item in self._json(run["results_json"], [])
                           if int(item.get("id") or -1) == passage_id
                           and str(item.get("source_id") or item.get("pmid") or "") == source_id), None)
            if result is None:
                raise EvidenceChainConflict("This passage was not in the saved search result.")
            if (str(result.get("document_sha256") or "")
                    != str(passage.get("document_sha256") or "")):
                raise EvidenceChainConflict("Source file changed. Run Find Evidence again.")
            current_text = str(passage.get("text_original") or passage.get("text") or "")
            if (str(result.get("text") or "") != current_text
                    or int(result.get("page") or 0) != int(passage.get("page") or 0)):
                raise EvidenceChainConflict(
                    "Evidence passage changed. Run Find Evidence again.")
            duplicate = c.execute(
                """SELECT l.id FROM evidence_links l
                   JOIN evidence_snapshots s ON s.id=l.snapshot_id
                   WHERE l.group_id=? AND l.removed_at IS NULL
                     AND s.source_id=? AND s.passage_id=?""",
                (group_id, source_id, passage_id),
            ).fetchone()
            if duplicate:
                return self._group_payload(c, group_row)

            managed = self._ensure_managed_citation(c, manuscript, paper, passage)
            paper_snapshot = {key: paper.get(key) for key in (
                "pmid", "source_id", "source_kind", "title", "authors", "journal",
                "year", "doi", "canonical_pmid")}
            c.execute(
                """INSERT INTO evidence_snapshots
                   (id,source_id,passage_id,quote_snapshot,page_snapshot,
                    section_snapshot,document_sha256,boxes_snapshot,page_width,
                    page_height,paper_snapshot,identifiers_snapshot,
                    provenance_snapshot,passage_search_run_id,search_rank,
                    search_score,actor_name,actor_role,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (snapshot_id, source_id, passage_id,
                 passage.get("text_original") or passage.get("text") or "",
                 passage.get("page"), passage.get("section") or "",
                 passage.get("document_sha256") or "",
                 canonical_json(passage.get("boxes") or []),
                 passage.get("page_width"), passage.get("page_height"),
                 canonical_json(paper_snapshot), canonical_json(identifiers or []),
                 canonical_json(provenance or []), search_run_id,
                 result.get("rank"), result.get("relevance"),
                 actor_name, actor_role, now),
            )
            c.execute(
                """INSERT INTO evidence_links
                   (id,group_id,snapshot_id,evidence_role,note,added_by,
                    added_role,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (link_id, group_id, snapshot_id, evidence_role,
                 str(note or "").strip()[:4000], actor_name, actor_role, now, now),
            )
            style = str(manuscript["citation_style"] or "apa")
            cluster = self._cluster_for_group(c, group_id, style)
            new_body, citation_start, citation_end, citation_text, changed = (
                self._replace_cluster(str(manuscript["body"] or ""), group, cluster))
            revision = int(manuscript["revision"]) + (1 if changed else 0)
            if changed:
                c.execute(
                    """UPDATE manuscripts SET body=?,revision=?,updated_at=? WHERE id=?""",
                    (new_body, revision, now, manuscript_id),
                )
            c.execute(
                """UPDATE evidence_groups
                   SET citation_status='normal',citation_start=?,citation_end=?,
                       citation_text=?,citation_body_revision=?,status='draft',
                       review_basis_hash=NULL,reviewed_at=NULL,reviewed_by=NULL,
                       updated_at=? WHERE id=?""",
                (citation_start, citation_end, citation_text, revision, now, group_id),
            )
            if changed:
                self.manuscripts._reconcile_evidence_groups(
                    c, manuscript_id, new_body, revision, now)
            append_evidence_event(
                c, manuscript_id=manuscript_id, group_id=group_id,
                event_type="evidence_added",
                payload={"link_id": link_id, "snapshot_id": snapshot_id,
                         "source_id": source_id, "passage_id": passage_id,
                         "evidence_role": evidence_role,
                         "citation_source_id": managed["source_id"]},
                actor_name=actor_name, actor_role=actor_role, created_at=now)
        return self.get_group(group_id)

    def update_evidence(self, group_id: str, link_id: str, *, expected_revision: int,
                        evidence_role: str | None = None, note: str | None = None,
                        manuscript_id: str = "main", actor_name: str = "",
                        actor_role: str = "Author") -> dict:
        if evidence_role is not None and evidence_role not in EVIDENCE_ROLES:
            raise EvidenceChainError("Choose a supported evidence role.")
        actor_name, actor_role = self.actor(actor_name, actor_role)
        now = time.time()
        with self.manuscripts.conn() as c:
            self._require_revision(c, manuscript_id, expected_revision)
            group = self._require_group(c, group_id, manuscript_id)
            if group["citation_status"] == "sync_needed":
                raise EvidenceChainConflict("Repair the managed citation first.")
            link = c.execute(
                """SELECT * FROM evidence_links
                   WHERE id=? AND group_id=? AND removed_at IS NULL""",
                (link_id, group_id),
            ).fetchone()
            if link is None:
                raise EvidenceChainNotFound("Evidence link not found.")
            role = evidence_role if evidence_role is not None else link["evidence_role"]
            clean_note = str(note).strip()[:4000] if note is not None else link["note"]
            c.execute(
                """UPDATE evidence_links SET evidence_role=?,note=?,updated_at=?
                   WHERE id=?""", (role, clean_note, now, link_id))
            c.execute(
                """UPDATE evidence_groups SET status='draft',review_basis_hash=NULL,
                   reviewed_at=NULL,reviewed_by=NULL,updated_at=? WHERE id=?""",
                (now, group_id),
            )
            append_evidence_event(
                c, manuscript_id=manuscript_id, group_id=group_id,
                event_type="evidence_updated",
                payload={"link_id": link_id, "evidence_role": role,
                         "note_changed": note is not None},
                actor_name=actor_name, actor_role=actor_role, created_at=now)
        return self.get_group(group_id)

    def remove_evidence(self, group_id: str, link_id: str, *, expected_revision: int,
                        manuscript_id: str = "main", actor_name: str = "",
                        actor_role: str = "Author") -> dict:
        actor_name, actor_role = self.actor(actor_name, actor_role)
        now = time.time()
        with self.manuscripts.conn() as c:
            manuscript = self._require_revision(c, manuscript_id, expected_revision)
            group_row = self._require_group(c, group_id, manuscript_id)
            group = dict(group_row)
            if group["citation_status"] == "sync_needed":
                raise EvidenceChainConflict("Repair the managed citation first.")
            link = c.execute(
                """SELECT * FROM evidence_links
                   WHERE id=? AND group_id=? AND removed_at IS NULL""",
                (link_id, group_id),
            ).fetchone()
            if link is None:
                raise EvidenceChainNotFound("Evidence link not found.")
            c.execute("UPDATE evidence_links SET removed_at=?,updated_at=? WHERE id=?",
                      (now, now, link_id))
            cluster = self._cluster_for_group(
                c, group_id, str(manuscript["citation_style"] or "apa"))
            new_body, citation_start, citation_end, citation_text, changed = (
                self._replace_cluster(str(manuscript["body"] or ""), group, cluster))
            revision = int(manuscript["revision"]) + (1 if changed else 0)
            if changed:
                c.execute(
                    "UPDATE manuscripts SET body=?,revision=?,updated_at=? WHERE id=?",
                    (new_body, revision, now, manuscript_id),
                )
            remaining = int(c.execute(
                """SELECT COUNT(*) FROM evidence_links
                   WHERE group_id=? AND removed_at IS NULL""", (group_id,)
            ).fetchone()[0])
            citation_status = "normal" if citation_text else "none"
            c.execute(
                """UPDATE evidence_groups SET citation_status=?,citation_start=?,
                   citation_end=?,citation_text=?,citation_body_revision=?,status='draft',
                   review_basis_hash=NULL,reviewed_at=NULL,reviewed_by=NULL,updated_at=?
                   WHERE id=?""",
                (citation_status, citation_start, citation_end, citation_text,
                 revision if citation_text else None, now, group_id),
            )
            if changed:
                self.manuscripts._reconcile_evidence_groups(
                    c, manuscript_id, new_body, revision, now)
            append_evidence_event(
                c, manuscript_id=manuscript_id, group_id=group_id,
                event_type="evidence_removed",
                payload={"link_id": link_id, "remaining_evidence": remaining},
                actor_name=actor_name, actor_role=actor_role, created_at=now)
        return self.get_group(group_id)

    def reanchor(self, group_id: str, *, start: int, end: int,
                 expected_revision: int, manuscript_id: str = "main",
                 actor_name: str = "", actor_role: str = "Author") -> dict:
        actor_name, actor_role = self.actor(actor_name, actor_role)
        now = time.time()
        with self.manuscripts.conn() as c:
            manuscript = self._require_revision(c, manuscript_id, expected_revision)
            group_row = self._require_group(c, group_id, manuscript_id)
            group = dict(group_row)
            body = str(manuscript["body"] or "")
            start, end, claim = self._selection(body, start, end)
            old_citation = str(group.get("citation_text") or "")
            if old_citation:
                old_start, old_end = int(group["citation_start"]), int(group["citation_end"])
                if body[old_start:old_end] != old_citation:
                    raise EvidenceChainConflict(
                        "Repair the citation before relinking this claim.")
                body = body[:old_start] + body[old_end:]
                if old_end <= start:
                    shift = old_end - old_start
                    start -= shift
                    end -= shift
                elif old_start < end:
                    raise EvidenceChainConflict(
                        "The claim selection overlaps its managed citation.")
            prefix, suffix = self._context(body, start, end)
            version = int(group["current_version"]) + 1
            cluster = self._cluster_for_group(
                c, group_id, str(manuscript["citation_style"] or "apa"))
            segment = self._citation_segment(body, end, cluster)
            new_body = body[:end] + segment + body[end:]
            revision = int(manuscript["revision"]) + (1 if new_body != manuscript["body"] else 0)
            if new_body != manuscript["body"]:
                c.execute(
                    "UPDATE manuscripts SET body=?,revision=?,updated_at=? WHERE id=?",
                    (new_body, revision, now, manuscript_id),
                )
            c.execute(
                """INSERT INTO evidence_group_versions
                   (group_id,version_number,claim_text,claim_hash,anchor_start,
                    anchor_end,anchor_prefix,anchor_suffix,manuscript_revision,
                    body_hash,reason,actor_name,actor_role,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (group_id, version, claim, body_sha256(claim), start, end,
                 prefix, suffix, revision, body_sha256(new_body), "reanchored",
                 actor_name, actor_role, now),
            )
            c.execute(
                """UPDATE evidence_groups SET current_version=?,status='draft',
                   anchor_status='anchored',anchor_start=?,anchor_end=?,
                   citation_status=?,citation_start=?,citation_end=?,citation_text=?,
                   citation_body_revision=?,review_basis_hash=NULL,reviewed_at=NULL,
                   reviewed_by=NULL,updated_at=? WHERE id=?""",
                (version, start, end, "normal" if segment else "none",
                 end if segment else None, end + len(segment) if segment else None,
                 segment, revision if segment else None, now, group_id),
            )
            self.manuscripts._reconcile_evidence_groups(
                c, manuscript_id, new_body, revision, now)
            append_evidence_event(
                c, manuscript_id=manuscript_id, group_id=group_id,
                event_type="group_reanchored",
                payload={"version": version, "claim_hash": body_sha256(claim),
                         "anchor_start": start, "anchor_end": end},
                actor_name=actor_name, actor_role=actor_role, created_at=now)
        return self.get_group(group_id)

    def repair_citation(self, group_id: str, *, start: int, end: int,
                        expected_revision: int, manuscript_id: str = "main",
                        actor_name: str = "", actor_role: str = "Author") -> dict:
        actor_name, actor_role = self.actor(actor_name, actor_role)
        now = time.time()
        with self.manuscripts.conn() as c:
            manuscript = self._require_revision(c, manuscript_id, expected_revision)
            group_row = self._require_group(c, group_id, manuscript_id)
            group = dict(group_row)
            body = str(manuscript["body"] or "")
            start, end = int(start), int(end)
            if start < 0 or end < start or end > len(body) or end - start > 500:
                raise EvidenceChainError("Select the citation text to repair.")
            anchor_start, anchor_end = int(group["anchor_start"]), int(group["anchor_end"])
            if start < anchor_end and end > anchor_start:
                raise EvidenceChainConflict("Citation repair cannot replace the claim text.")
            old = str(group.get("citation_text") or "")
            if old and body[int(group["citation_start"]):int(group["citation_end"])] == old:
                if (start, end) != (int(group["citation_start"]), int(group["citation_end"])):
                    raise EvidenceChainConflict("Select the current managed citation exactly.")
            cluster = self._cluster_for_group(
                c, group_id, str(manuscript["citation_style"] or "apa"))
            base = body[:start] + body[end:]
            segment = self._citation_segment(base, start, cluster)
            new_body = body[:start] + segment + body[end:]
            revision = int(manuscript["revision"]) + 1
            c.execute(
                "UPDATE manuscripts SET body=?,revision=?,updated_at=? WHERE id=?",
                (new_body, revision, now, manuscript_id),
            )
            c.execute(
                """UPDATE evidence_groups SET citation_status=?,citation_start=?,
                   citation_end=?,citation_text=?,citation_body_revision=?,status='draft',
                   review_basis_hash=NULL,reviewed_at=NULL,reviewed_by=NULL,updated_at=?
                   WHERE id=?""",
                ("normal" if segment else "none", start if segment else None,
                 start + len(segment) if segment else None, segment,
                 revision if segment else None, now, group_id),
            )
            self.manuscripts._reconcile_evidence_groups(
                c, manuscript_id, new_body, revision, now)
            append_evidence_event(
                c, manuscript_id=manuscript_id, group_id=group_id,
                event_type="citation_repaired",
                payload={"selection_start": start, "selection_end": end,
                         "citation_hash": body_sha256(segment)},
                actor_name=actor_name, actor_role=actor_role, created_at=now)
        return self.get_group(group_id)

    @staticmethod
    def _review_basis(group: dict, links: list[dict]) -> str:
        basis = {
            "group_id": group["id"],
            "version": group["current_version"],
            "claim_hash": group["claim"]["claim_hash"],
            "citation_text": group.get("citation_text") or "",
            "evidence": [{"link_id": item["id"],
                          "snapshot_id": item["snapshot_id"],
                          "role": item["evidence_role"],
                          "note": item["note"],
                          "document_sha256": item["document_sha256"]}
                         for item in links],
        }
        return hashlib.sha256(canonical_json(basis).encode("utf-8")).hexdigest()

    def review(self, group_id: str, *, expected_revision: int,
               current_hashes: dict[str, str], manuscript_id: str = "main",
               actor_name: str = "", actor_role: str = "Author") -> dict:
        actor_name, actor_role = self.actor(actor_name, actor_role)
        now = time.time()
        with self.manuscripts.conn() as c:
            self._require_revision(c, manuscript_id, expected_revision)
            row = self._require_group(c, group_id, manuscript_id)
            group = self._group_payload(c, row, current_hashes)
            if group["review_blockers"]:
                raise EvidenceChainConflict(
                    "Evidence Group is not reviewable: " + ", ".join(group["review_blockers"]))
            basis = self._review_basis(group, group["evidence"])
            c.execute(
                """UPDATE evidence_groups SET status='reviewed',review_basis_hash=?,
                   reviewed_at=?,reviewed_by=?,updated_at=? WHERE id=?""",
                (basis, now, actor_name, now, group_id),
            )
            append_evidence_event(
                c, manuscript_id=manuscript_id, group_id=group_id,
                event_type="group_reviewed", payload={"review_basis_hash": basis},
                actor_name=actor_name, actor_role=actor_role, created_at=now)
        return self.get_group(group_id, current_hashes=current_hashes)

    def legacy_unassigned(self, manuscript_id: str = "main") -> list[dict]:
        with self.manuscripts.conn() as c:
            rows = c.execute(
                """SELECT ce.* FROM citation_evidence ce
                   WHERE ce.manuscript_id=? AND NOT EXISTS (
                     SELECT 1 FROM evidence_snapshots s
                     JOIN evidence_links l ON l.snapshot_id=s.id
                     JOIN evidence_groups g ON g.id=l.group_id
                     WHERE g.manuscript_id=ce.manuscript_id
                       AND s.source_id=ce.pmid
                       AND COALESCE(s.passage_id,-1)=COALESCE(ce.passage_id,-1)
                   ) ORDER BY ce.created_at,ce.id""",
                (manuscript_id,),
            ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["source_id"] = item.pop("pmid")
            item["quote"] = item.pop("quote_snapshot")
            item["page"] = item.pop("page_snapshot")
            item["section"] = item.pop("section_snapshot")
            item["boxes"] = self._json(item.pop("boxes_snapshot"), [])
            item["origin"] = "legacy_citation"
            out.append(item)
        return out

    def events(self, manuscript_id: str = "main") -> list[dict]:
        with self.manuscripts.conn() as c:
            rows = c.execute(
                """SELECT * FROM evidence_events WHERE manuscript_id=?
                   ORDER BY created_at,id""", (manuscript_id,)).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            # event_json is the text that was hashed; event is the same, parsed.
            item["event"] = self._json(item["event_json"], {})
            out.append(item)
        return out

    def search_runs(self, manuscript_id: str = "main") -> list[dict]:
        # results_json stays out: it holds the text of every candidate passage.
        with self.manuscripts.conn() as c:
            rows = c.execute(
                """SELECT r.id,r.group_id,r.version_number,r.query,r.algorithm,
                          r.result_limit,r.actor_name,r.actor_role,r.created_at
                   FROM passage_search_runs r
                   JOIN evidence_groups g ON g.id=r.group_id
                   WHERE g.manuscript_id=? ORDER BY r.created_at,r.id""",
                (manuscript_id,)).fetchall()
        return [dict(row) for row in rows]

    def verify_audit(self, manuscript_id: str = "main",
                     events: list[dict] | None = None) -> dict:
        if events is None:
            events = self.events(manuscript_id)
        errors, head = chain_errors(events)
        return {"manuscript_id": manuscript_id, "valid": not errors,
                "event_count": len(events), "head_hash": head,
                "errors": errors, "verification": "tamper-evident"}

    def export_data(self, *, manuscript_id: str = "main",
                    current_hashes: dict[str, str] | None = None) -> dict:
        # The parts of an export are separate reads. If an event was written
        # while they ran, read again: the groups have to be the ones these
        # events describe, or the export would not verify.
        while True:
            events = self.events(manuscript_id)
            manuscript = self.manuscripts.get(manuscript_id)
            groups = self.list_groups(manuscript_id=manuscript_id,
                                      include_archived=True,
                                      current_hashes=current_hashes)
            unassigned = self.legacy_unassigned(manuscript_id)
            search_runs = self.search_runs(manuscript_id)
            if len(self.events(manuscript_id)) == len(events):
                break
        incomplete = [group["id"] for group in groups
                      if group["effective_status"] != "reviewed"]
        # From the list that is exported, so the audit block describes these events.
        audit = self.verify_audit(manuscript_id, events)
        complete = bool(groups) and not incomplete and audit["valid"]
        return {
            "format": EXPORT_FORMAT,
            "generator": {"name": "Evidica", "version": __version__},
            "generated_at": time.time(),
            "verification_status": "complete" if complete else "incomplete",
            "incomplete_groups": incomplete,
            "manuscript": {key: manuscript.get(key) for key in
                           ("id", "title", "body", "citation_style", "revision",
                            "created_at", "updated_at")},
            "groups": groups,
            "unassigned_evidence": unassigned,
            "search_runs": search_runs,
            "events": events,
            "audit": audit,
        }


def evidence_chain_markdown(data: dict) -> str:
    manuscript = data["manuscript"]
    lines = [f"# Evidence Chain — {manuscript.get('title') or 'Untitled manuscript'}", "",
             f"Verification: **{data['verification_status']}**",
             f"Audit chain: **{'valid' if data['audit']['valid'] else 'invalid'}** "
             f"({data['audit']['event_count']} events)", ""]
    for group in data["groups"]:
        claim = (group.get("claim") or {}).get("claim_text") or ""
        lines.extend([f"## {group.get('label') or group['id']}", "",
                      f"- Status: {group['effective_status']}",
                      f"- Claim version: {group['current_version']}",
                      f"- Claim: {claim}", ""])
        for item in group.get("evidence", []):
            paper = item.get("paper") or {}
            lines.extend([
                f"### {item['evidence_role']} — {paper.get('title') or item['source_id']}", "",
                f"> {item.get('quote') or ''}", "",
                f"Page: {item.get('page') or '—'} · Source: {item['source_id']} · "
                f"File: {item.get('source_status')}",
                f"Note: {item.get('note') or '—'}", "",
            ])
    lines.extend(["## Human decision history", ""])
    for event in data.get("events", []):
        payload = event.get("event") or {}
        lines.append(f"- {payload.get('event_type', event.get('event_type'))} — "
                     f"{event.get('actor_name')} ({event.get('actor_role')})")
    return "\n".join(lines).rstrip() + "\n"


def evidence_chain_pdf(data: dict, font_path: str | Path | None = None) -> bytes:
    try:
        from reportlab.lib.enums import TA_LEFT
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import (PageBreak, Paragraph, SimpleDocTemplate,
                                        Spacer)
    except ImportError as exc:  # pragma: no cover - packaging guard
        raise RuntimeError("PDF export requires reportlab.") from exc
    from xml.sax.saxutils import escape
    from .util import pdf_font

    font_name = pdf_font(font_path)
    styles = getSampleStyleSheet()
    title = ParagraphStyle("EvidenceTitle", parent=styles["Title"],
                           fontName=font_name, fontSize=20, leading=26,
                           spaceAfter=10)
    heading = ParagraphStyle("EvidenceHeading", parent=styles["Heading2"],
                             fontName=font_name, fontSize=14, leading=19,
                             spaceBefore=10, spaceAfter=6)
    body = ParagraphStyle("EvidenceBody", parent=styles["BodyText"],
                          fontName=font_name, fontSize=9.5, leading=15,
                          alignment=TA_LEFT, spaceAfter=5)
    quote = ParagraphStyle("EvidenceQuote", parent=body, leftIndent=10,
                           borderColor="#D7C45A", borderWidth=1,
                           borderPadding=6, spaceBefore=4, spaceAfter=8)
    output = io.BytesIO()
    doc = SimpleDocTemplate(output, pagesize=A4, rightMargin=18 * mm,
                            leftMargin=18 * mm, topMargin=18 * mm,
                            bottomMargin=18 * mm,
                            title=f"Evidence Chain — {data['manuscript'].get('title')}")
    story = [Paragraph(escape(f"Evidence Chain — {data['manuscript'].get('title') or 'Untitled manuscript'}"), title),
             Paragraph(escape(f"Verification: {data['verification_status']} · Audit chain: "
                              f"{'valid' if data['audit']['valid'] else 'invalid'}"), body),
             Spacer(1, 4 * mm)]
    for group in data["groups"]:
        story.append(Paragraph(escape(group.get("label") or group["id"]), heading))
        claim = (group.get("claim") or {}).get("claim_text") or ""
        story.append(Paragraph(escape(f"Status: {group['effective_status']} · Claim v{group['current_version']}"), body))
        story.append(Paragraph(escape(claim).replace("\n", "<br/>"), quote))
        for item in group.get("evidence", []):
            paper = item.get("paper") or {}
            story.append(Paragraph(escape(
                f"{item['evidence_role']} — {paper.get('title') or item['source_id']}"), body))
            story.append(Paragraph(escape(item.get("quote") or "").replace("\n", "<br/>"), quote))
            story.append(Paragraph(escape(
                f"Page {item.get('page') or '—'} · {item['source_id']} · {item.get('source_status')} · "
                f"Note: {item.get('note') or '—'}"), body))
    story.extend([PageBreak(), Paragraph("Human decision history", heading)])
    for event in data.get("events", []):
        payload = event.get("event") or {}
        story.append(Paragraph(escape(
            f"{payload.get('event_type', event.get('event_type'))} — "
            f"{event.get('actor_name')} ({event.get('actor_role')})"), body))
    doc.build(story)
    return output.getvalue()


def evidence_chain_zip(data: dict, font_path: str | Path | None = None) -> bytes:
    files = {
        EXPORT_JSON: (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        "evidence-chain.md": evidence_chain_markdown(data).encode("utf-8"),
        "evidence-chain.pdf": evidence_chain_pdf(data, font_path),
    }
    manifest = "".join(
        f"{hashlib.sha256(payload).hexdigest()}  {name}\n"
        for name, payload in files.items())
    files[EXPORT_MANIFEST] = manifest.encode("utf-8")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in files.items():
            archive.writestr(name, payload)
    return output.getvalue()
