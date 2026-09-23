"""Pull your Obsidian inline tags into the DB (Obsidian -> Evidica).

Two note layouts are supported:

  1. PMID and tags on the SAME line:
         Smith 2021 — PMID: 12345678 #core #s1
  2. Tags on a Markdown HEADING, PMID on a line inside that section
     (the layout the scraper export uses):
         ## [1] Some title. #core #s2
         - **PMID:** [12345678](https://pubmed.ncbi.nlm.nih.gov/12345678/)

For each .md file we track the tags on the most recent heading and apply them to
a PMID found later in that section, unless the PMID's own line carries tags (an
explicit same-line tag always wins). A new heading resets the scope, so an
untagged paper never inherits the previous one's tags.

The regexes below are the shared contract for both directions of sync; the
write-back half (Evidica -> Obsidian) lives in stages/sync.py and reuses them.
"""
import re
from pathlib import Path

from .base import Stage
from ..settings import vault as get_vault, stream_ids
from ..config import TRIAGE_TAGS

PMID_RE = re.compile(r"\b(\d{7,8})\b")
EVIDICA_ID_RE = re.compile(
    r"\*\*Evidica\s+ID:\*\*\s*(?:\[)?([A-Za-z0-9_.:-]+)", re.I)
TAG_RE = re.compile(r"#([A-Za-z0-9_]+)")
HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+")   # a Markdown heading line


def paper_id_from_line(line: str):
    """Parse the stable local ID, preferring the explicit v3 export field."""
    if match := EVIDICA_ID_RE.search(line):
        return match.group(1)
    if "pmid" in line.lower() and (match := PMID_RE.search(line)):
        return match.group(1)
    return None


class TriageStage(Stage):
    name = "triage-sync"

    def _tags(self, text: str) -> set:
        return {t.lower() for t in TAG_RE.findall(text)}

    def run(self, *, vault: Path = None) -> dict:
        vault = vault or get_vault()
        if not vault:
            return {"error": "no Obsidian vault is set (Settings -> Obsidian vault folder)"}
        vault = Path(str(vault).strip()).expanduser()   # tolerate ~ and stray spaces
        if not vault.exists():
            return {"error": f"vault not found: {vault}"}
        streams = stream_ids()
        updated = skipped = 0
        for md in vault.rglob("*.md"):
            heading_tags = set()
            section_paper_id = None
            for line in md.read_text(encoding="utf-8",
                                     errors="ignore").splitlines():
                if HEADING_RE.match(line):
                    # tags on a heading set the scope for the section under it
                    heading_tags = self._tags(HEADING_RE.sub("", line, count=1))
                    section_paper_id = None
                parsed_id = paper_id_from_line(line)
                if not parsed_id:
                    continue
                if EVIDICA_ID_RE.search(line):
                    section_paper_id = parsed_id
                elif section_paper_id:
                    # v3 exports list the stable Evidica ID before optional
                    # PMID/PMCID identifiers.  Those lines describe the same
                    # record and must not apply/count the section twice.
                    continue
                paper_id = section_paper_id or parsed_id
                if not self.db.get(paper_id):
                    skipped += 1
                    continue
                line_tags = self._tags(line)
                tags = line_tags or heading_tags    # same-line wins; heading is fallback
                fields = {}
                triage = next((t for t in TRIAGE_TAGS if t in tags), None)
                stream = next((s for s in streams if s in tags), None)
                if triage:
                    fields["triage_tag"] = triage
                if stream:
                    fields["stream"] = stream
                if fields:
                    self.db.update(paper_id, **fields)
                    updated += 1
        self.db.log(None, self.name, f"updated {updated}, skipped {skipped}")
        return {"updated": updated, "skipped_unknown_pmid": skipped}
