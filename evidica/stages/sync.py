"""Bidirectional triage sync between Obsidian markdown and the DB.

One button, two directions. We keep a small "last-agreed" snapshot per PMID
(`sync_state.json` in the work dir) and do a 3-way merge per field:

    base = value at the last successful sync   (the common ancestor)
    md   = value parsed from the markdown now
    db   = value in the database now

  • md == db                      -> already agree, nothing to do
  • only one side changed         -> propagate that side
  • both changed (real conflict)  -> last-write-wins by timestamp, and reported

Deliberate defaults:
  - Conflicts resolve by most-recent edit (file mtime vs DB updated_at) and are
    listed in the report so nothing is lost silently.
  - Never delete a tag from a note. Clearing a verdict in Evidica does NOT strip
    the tag from your markdown (the note is the durable record); the cleared
    state simply stays in Evidica. Clearing a tag *in the note*, however, does
    propagate (it clears the field in Evidica).
  - The tag is written where it was read from: the heading line for the section
    layout, the PMID's own line for the same-line layout. Other text is kept.
  - A paper in Evidica but in no note is reported, never injected into a file.
  - If a note can't be written (e.g. read-only), it's reported and the snapshot
    is left untouched so the next sync retries instead of assuming success.

`run(dry_run=True)` computes the same plan but writes nothing. That powers
the UI "preview" step shown before any note is touched.
"""
import json
import os
from pathlib import Path

from .base import Stage
from .triage import EVIDICA_ID_RE, TAG_RE, HEADING_RE, paper_id_from_line
from ..settings import vault as get_vault, stream_ids
from ..config import TRIAGE_TAGS, WORK_DIR

STATE_PATH = WORK_DIR / "sync_state.json"


def reset_state():
    """Forget the last-agreed snapshot (called when the library is cleared, so a
    fresh import re-reads every tag instead of treating notes as unchanged)."""
    try:
        STATE_PATH.unlink()
    except FileNotFoundError:
        pass


def _tags(text: str) -> set:
    return {t.lower() for t in TAG_RE.findall(text)}


def _set_token(line: str, new: str, vocab) -> str:
    """Set the #new tag on a line: replace whichever #<vocab> token is already
    there, else append. Other text (and unrelated hashtags) are left untouched."""
    vocab = set(vocab)
    if _tags(line) & vocab:
        def repl(m):
            return f"#{new}" if m.group(1).lower() in vocab else m.group(0)
        return TAG_RE.sub(repl, line)
    return line.rstrip() + f" #{new}"


class SyncStage(Stage):
    name = "sync"

    # ---- snapshot -----------------------------------------------------
    def _load_state(self) -> dict:
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_state(self, state: dict):
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")

    # ---- parse markdown, remembering where each tag could be written ---
    def _parse(self, vault: Path, streams):
        """pmid -> {triage, stream, file, idx (line to edit), mtime}.

        A PMID can appear in several per-query files. Keep the first non-None
        verdict/stream (a tagged copy wins over an untagged one), so an untagged
        duplicate never shadows a tagged one. This matches how import merges, so
        a fresh import leaves nothing for sync to 'fix'. The write-back location
        points at the occurrence that actually carries the tag."""
        found = {}
        for md in sorted(vault.rglob("*.md")):
            try:
                lines = md.read_text(encoding="utf-8", errors="ignore").splitlines()
                mtime = os.path.getmtime(md)
            except OSError:
                continue
            heading_idx, heading_tags, section_paper_id = None, set(), None
            for i, line in enumerate(lines):
                if HEADING_RE.match(line):
                    heading_idx, heading_tags = i, _tags(HEADING_RE.sub("", line, count=1))
                    section_paper_id = None
                parsed_id = paper_id_from_line(line)
                if not parsed_id:
                    continue
                if EVIDICA_ID_RE.search(line):
                    section_paper_id = parsed_id
                pmid = section_paper_id or parsed_id
                line_tags = _tags(line)
                idx, scope = (i, line_tags) if line_tags else (heading_idx, heading_tags)
                triage = next((t for t in TRIAGE_TAGS if t in scope), None)
                stream = next((s for s in streams if s in scope), None)
                tagged = triage is not None or stream is not None
                rec = found.get(pmid)
                if rec is None:
                    found[pmid] = {"triage": triage, "stream": stream,
                                   "file": str(md),
                                   "idx": idx if idx is not None else i,
                                   "mtime": mtime, "_tagged_loc": tagged}
                else:
                    if rec["triage"] is None and triage is not None:
                        rec["triage"] = triage
                    if rec["stream"] is None and stream is not None:
                        rec["stream"] = stream
                    if not rec["_tagged_loc"] and tagged:
                        rec["file"] = str(md)
                        rec["idx"] = idx if idx is not None else i
                        rec["_tagged_loc"] = True
                    rec["mtime"] = max(rec["mtime"], mtime)
        return found

    def _write_md(self, plan, streams):
        """plan: list of dicts {file, idx, field, value}. One read+write per file.
        Returns a list of {file, error} for files that could not be written."""
        by_file = {}
        for w in plan:
            by_file.setdefault(w["file"], []).append(w)
        errors = []
        for file, edits in by_file.items():
            p = Path(file)
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")
            except OSError as e:
                errors.append({"file": file, "error": str(e)})
                continue
            newline = "\r\n" if "\r\n" in text else "\n"
            trailing = text.endswith(("\n", "\r"))
            lines = text.splitlines()
            for w in edits:
                vocab = TRIAGE_TAGS if w["field"] == "triage" else streams
                lines[w["idx"]] = _set_token(lines[w["idx"]], w["value"], vocab)
            try:
                p.write_text(newline.join(lines) + (newline if trailing else ""),
                             encoding="utf-8")
            except OSError as e:
                errors.append({"file": file, "error": str(e)})
        return errors

    # ---- the reconcile ------------------------------------------------
    def run(self, *, vault: Path = None, dry_run: bool = False) -> dict:
        vault = vault or get_vault()
        if not vault:
            return {"error": "no Obsidian vault is set (Settings -> Obsidian vault folder)"}
        vault = Path(str(vault).strip()).expanduser()   # tolerate ~ and stray spaces
        if not vault.exists():
            return {"error": f"vault not found: {vault}"}

        streams = stream_ids()
        state = self._load_state()
        md = self._parse(vault, streams)
        report = {"to_db": [], "to_md": [], "conflicts": [], "errors": [],
                  "dry_run": dry_run}
        md_plan = []
        new_state = {pmid: dict(v) for pmid, v in state.items()}

        def snap(pmid, field, value):
            new_state.setdefault(pmid, {})[field] = value

        # papers curated in Evidica but in no note still need reporting, so widen
        # the universe beyond what's in the notes/snapshot to include them.
        # Archive is local organization only; sync continues to reconcile the
        # complete record set without restoring or changing archive state.
        curated = {r["pmid"] for r in self.db.list(scope="all")
                   if r.get("triage_tag") or r.get("stream")}
        for pmid in sorted(set(md) | set(state) | curated):
            row = self.db.get(pmid)
            if not row:
                continue  # not in the library, so search it first, then it can sync
            md_rec = md.get(pmid)
            for field in ("triage", "stream"):
                col = "triage_tag" if field == "triage" else "stream"
                base = (state.get(pmid) or {}).get(field)
                db_v = row.get(col)

                if md_rec is None:
                    # paper isn't in any note: notes carry no info, never force DB.
                    if db_v != base and db_v is not None:
                        report["to_md"].append(
                            {"pmid": pmid, "field": field, "value": db_v,
                             "note": "not in any markdown file, skipped"})
                    continue  # snapshot frozen

                md_v = md_rec[field]
                if md_v == db_v:
                    snap(pmid, field, db_v)
                    continue

                md_changed = md_v != base
                db_changed = db_v != base
                if md_changed and not db_changed:
                    winner = ("md", md_v)
                elif db_changed and not md_changed:
                    winner = ("db", db_v)
                else:                                       # both changed -> conflict
                    md_t = md_rec["mtime"]
                    db_t = row.get("updated_at") or 0
                    winner = ("md", md_v) if md_t >= db_t else ("db", db_v)
                    report["conflicts"].append(
                        {"pmid": pmid, "field": field, "md": md_v, "db": db_v,
                         "winner": winner[0]})

                side, val = winner
                if side == "md":
                    # note wins -> mirror into DB (val may be None: note cleared the tag)
                    if not dry_run:
                        self.db.update(pmid, **{col: val})
                    report["to_db"].append({"pmid": pmid, "field": field, "value": val})
                    snap(pmid, field, val)
                else:
                    if val is not None:                     # DB wins -> write into note
                        md_plan.append({"file": md_rec["file"], "idx": md_rec["idx"],
                                        "field": field, "value": val,
                                        "pmid": pmid, "base": base})
                        report["to_md"].append({"pmid": pmid, "field": field, "value": val})
                        snap(pmid, field, val)
                    # DB cleared to None: never delete the note's tag; freeze snapshot
                    # so the cleared state persists without forcing a note deletion.

        if not dry_run:
            errors = self._write_md(md_plan, streams)
            failed = {e["file"] for e in errors}
            for w in md_plan:                               # couldn't write a note ->
                if w["file"] in failed:                     # don't claim agreement
                    snap(w["pmid"], w["field"], w["base"])  # retry on the next sync
            report["errors"] = errors
            self._save_state(new_state)
            self.db.log(None, self.name,
                        f"to_db {len(report['to_db'])}, to_md {len(report['to_md'])}, "
                        f"conflicts {len(report['conflicts'])}, errors {len(errors)}")
        return report
