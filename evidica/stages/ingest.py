"""Import papers from your scraped Obsidian notes into the library.

Your scraper writes one section per paper:

    ## [1] Some title. #core #s2
    - **Authors:** A, B, C, et al.
    - **Journal:** Journal Name (2020)
    - **PMID:** [12345678](https://pubmed.ncbi.nlm.nih.gov/12345678/)
    - **DOI:** [10.x/y](https://doi.org/10.x/y)
    - **Type:** ...
    **Abstract:**
    ...text...

This reads those sections and upserts a Paper per stable Evidica ID (or legacy
PMID), including title, authors, journal, year, DOI, abstract, identifiers, and
the heading's triage/stream tags. It auto-registers any stream ids it finds.
Upsert preserves curation already in the library, so
re-importing refreshes metadata without clobbering verdicts (use Sync for
two-way tag changes). It never deletes papers. A backup is taken by the caller
(the web endpoint) before this runs, so an import is undoable via Restore.
"""
import re

from pathlib import Path

from .base import Stage
from .triage import EVIDICA_ID_RE, PMID_RE, TAG_RE, HEADING_RE
from ..models import Paper
from ..settings import (vault as get_vault, streams as get_streams,
                        save as settings_save)
from ..config import TRIAGE_TAGS

_AUTHORS = re.compile(r"\*\*Authors?:\*\*\s*(.+)", re.I)
_JOURNAL = re.compile(r"\*\*Journal:\*\*\s*(.+)", re.I)
_DOI = re.compile(r"\*\*DOI:\*\*\s*\[?([^\]\)\s]+)", re.I)
_PMCID = re.compile(r"\*\*PMCID:\*\*\s*\[?([^\]\)\s]+)", re.I)
_OPENALEX = re.compile(r"\*\*OpenAlex:\*\*\s*\[?([^\]\)\s]+)", re.I)
_EUROPEPMC = re.compile(r"\*\*Europe\s+PMC:\*\*\s*\[?([^\]\)\s]+)", re.I)
_YEAR = re.compile(r"\((\d{4})\)")
_INDEX = re.compile(r"^\[\d+\]\s*")                       # the [N] before a title
_TRAILING_TAGS = re.compile(r"(?:\s+#[A-Za-z0-9_]+)+\s*$")
_ABSTRACT = re.compile(r"\s*\*\*Abstract:?\*\*\s*", re.I)
_QUERY_LINE = re.compile(r"\*\*Query:\*\*\s*(.+)", re.I)   # provenance, per file or paper


def _clean_query(q: str) -> str:
    return q.strip().strip("`").strip()


class IngestStage(Stage):
    name = "import-notes"

    def run(self, *, vault=None) -> dict:
        vault = vault or get_vault()
        if not vault:
            return {"error": "no Obsidian vault is set (Settings -> Obsidian vault folder)"}
        vault = Path(str(vault).strip()).expanduser()
        if not vault.exists():
            return {"error": f"vault not found: {vault}"}

        configured = {s["id"] for s in get_streams()}
        discovered: set[str] = set()
        skipped = 0
        records: dict[str, Paper] = {}     # one merged Paper per local paper ID
        inconsistent: dict[str, set] = {}  # records tagged differently across files

        # sorted() makes the merge deterministic across files
        for md in sorted(vault.rglob("*.md")):
            text = md.read_text(encoding="utf-8", errors="ignore")
            file_query = self._file_query(text)            # the **Query:** header
            for head, body in self._sections(text.splitlines()):
                paper = self._parse_section(head, body, discovered, file_query)
                if not paper:
                    # only count sections that look like a paper but had no ID,
                    # so the document title / frontmatter heading isn't flagged.
                    if self._looks_like_paper(head, body):
                        skipped += 1
                    continue
                cur = records.get(paper.pmid)
                if cur is None:
                    records[paper.pmid] = paper
                else:
                    self._merge(cur, paper, inconsistent)   # prefer a tagged copy

        imported = updated = 0
        for pmid, paper in records.items():
            # union the paper's query provenance with anything already on file
            qs = set(self.db.queries_for(pmid)) | set((paper.raw or {}).get("queries", []))
            if qs:
                paper.raw = {**(paper.raw or {}), "queries": sorted(qs)}
            if self.db.get(pmid) is not None:
                updated += 1
            else:
                imported += 1
            self.db.upsert_paper(paper)
            identifiers = (paper.raw or {}).get("identifiers") or {}
            if hasattr(self.db, "register_identifier"):
                for scheme, value in identifiers.items():
                    if value:
                        self.db.register_identifier(pmid, scheme, value)

        # auto-register stream ids found in the notes so they show in the UI
        streams_added = sorted(discovered - configured)
        if streams_added:
            merged = list(get_streams()) + [
                {"id": s, "label": s, "color": "#7f8a95"} for s in streams_added]
            settings_save({"search_streams": merged})

        self.db.log(None, self.name,
                    f"imported {imported}, updated {updated}, skipped {skipped}, "
                    f"inconsistent {len(inconsistent)}")
        return {"imported": imported, "updated": updated,
                "skipped_no_pmid": skipped, "skipped_no_identifier": skipped,
                "streams_added": streams_added,
                "inconsistent": [{"pmid": p, "issues": sorted(v)}
                                 for p, v in sorted(inconsistent.items())]}

    def _merge(self, cur: Paper, new: Paper, inconsistent: dict):
        """Combine repeat occurrences of one paper ID across files: fill missing
        metadata, keep the first non-None verdict/stream (a tagged copy beats an
        untagged one), and flag a genuine clash for review instead of
        guessing: the same paper tagged differently in two files."""
        for f in ("title", "authors", "journal", "doi", "abstract"):
            if not getattr(cur, f) and getattr(new, f):
                setattr(cur, f, getattr(new, f))
        if cur.year is None and new.year is not None:
            cur.year = new.year
        # union query provenance across the files this paper appears in
        cq = set((cur.raw or {}).get("queries", [])) | set((new.raw or {}).get("queries", []))
        current_ids = dict((cur.raw or {}).get("identifiers") or {})
        current_ids.update({
            scheme: value
            for scheme, value in ((new.raw or {}).get("identifiers") or {}).items()
            if value and not current_ids.get(scheme)
        })
        raw = {**(cur.raw or {})}
        if cq:
            raw["queries"] = sorted(cq)
        if current_ids:
            raw["identifiers"] = current_ids
        cur.raw = raw
        if new.triage_tag is not None:
            if cur.triage_tag is None:
                cur.triage_tag = new.triage_tag
            elif cur.triage_tag != new.triage_tag:
                inconsistent.setdefault(cur.pmid, set()).add(
                    f"triage: {cur.triage_tag} vs {new.triage_tag}")
        if new.stream is not None:
            if cur.stream is None:
                cur.stream = new.stream
            elif cur.stream != new.stream:
                inconsistent.setdefault(cur.pmid, set()).add(
                    f"stream: {cur.stream} vs {new.stream}")

    # ---- parsing ------------------------------------------------------
    def _sections(self, lines):
        """Split a file into (heading_line, body_lines) per Markdown heading.
        Lines before the first heading are ignored."""
        out, head, body = [], None, []
        for line in lines:
            if HEADING_RE.match(line):
                if head is not None:
                    out.append((head, body))
                head, body = line, []
            elif head is not None:
                body.append(line)
        if head is not None:
            out.append((head, body))
        return out

    def _looks_like_paper(self, head, body):
        """Recognize indexed sections or bodies carrying a stable/external ID."""
        h = HEADING_RE.sub("", head, count=1).lstrip()
        return bool(_INDEX.match(h)) or any(
            "evidica id" in line.lower() or "pmid" in line.lower()
            for line in body)

    def _file_query(self, text):
        """The file-level **Query:** header (in the preamble before the first
        '## [N]' paper section), as the scraper writes it."""
        preamble = re.split(r"^#{1,6}\s+\[", text, maxsplit=1, flags=re.M)[0]
        m = _QUERY_LINE.search(preamble)
        return _clean_query(m.group(1)) if m else None

    def _parse_section(self, head, body, discovered, file_query=None):
        # v3 exports carry an explicit stable local ID. Legacy notes continue to
        # round-trip by using their PMID as that key.
        joined = "\n".join(body)
        explicit = EVIDICA_ID_RE.search(joined)
        pmid_src = "\n".join(l for l in body if "pmid" in l.lower())
        pmid_match = PMID_RE.search(pmid_src)
        key = explicit.group(1) if explicit else (
            pmid_match.group(1) if pmid_match else None)
        if not key:
            return None
        pmid = key

        title = _TRAILING_TAGS.sub("", _INDEX.sub("", HEADING_RE.sub("", head, count=1))).strip()

        ordered = [t.lower() for t in TAG_RE.findall(head)]
        triage = next((t for t in ordered if t in TRIAGE_TAGS), None)
        nontriage = [t for t in ordered if t not in TRIAGE_TAGS]
        discovered.update(nontriage)
        stream = nontriage[0] if nontriage else None

        authors = journal = doi = pmcid = openalex = europepmc = None
        year = None
        for l in body:
            if authors is None and (a := _AUTHORS.search(l)):
                authors = a.group(1).strip()
            if journal is None and (j := _JOURNAL.search(l)):
                jt = j.group(1).strip()
                if (ym := _YEAR.search(jt)):
                    year = int(ym.group(1))
                journal = _YEAR.sub("", jt).strip().rstrip("()").strip()
            if doi is None and (d := _DOI.search(l)):
                doi = d.group(1).strip()
            if pmcid is None and (d := _PMCID.search(l)):
                pmcid = d.group(1).strip()
            if openalex is None and (d := _OPENALEX.search(l)):
                openalex = d.group(1).strip()
            if europepmc is None and (d := _EUROPEPMC.search(l)):
                europepmc = d.group(1).strip()

        # query provenance: per-paper "- **Query:**" lines win over the file header
        section_qs = [_clean_query(mq.group(1)) for l in body
                      if (mq := _QUERY_LINE.search(l))]
        qs = section_qs or ([file_query] if file_query else [])
        identifiers = {k: v for k, v in {
            "pmid": pmid_match.group(1) if pmid_match else None,
            "doi": doi, "pmcid": pmcid, "openalex": openalex,
            "europepmc": europepmc,
        }.items() if v}
        raw = {"identifiers": identifiers}
        if qs:
            raw["queries"] = qs

        return Paper(pmid=pmid, title=title, authors=authors or "",
                     journal=journal or "", year=year, doi=doi,
                     abstract=self._abstract(body),
                     triage_tag=triage, stream=stream, raw=raw)

    def _abstract(self, body):
        out, grabbing = [], False
        for l in body:
            if _ABSTRACT.match(l):
                grabbing = True
                rest = _ABSTRACT.sub("", l, count=1)
                if rest.strip():
                    out.append(rest.strip())
                continue
            if grabbing:
                if l.strip() == "---":
                    break
                out.append(l)
        return "\n".join(out).strip()
