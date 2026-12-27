"""Write the library out as files (Evidica -> disk).

Two formats:
  • Markdown, grouped **by stream**, in the same section layout the scraper and
    Import/Sync use, so an export round-trips back through Import/Sync
    without loss. Each paper keeps its triage/stream tags and a "- **Query:**"
    provenance line (the search keyword that surfaced it).
  • CSV, one row per paper, for Excel / Sheets.

Markdown is how a paper that entered via Evidica Search (and so has no note yet)
becomes visible in Obsidian: export writes a `<stream>.md` per stream.
"""
import csv
import io
import re
from datetime import date
from string import ascii_lowercase

from .base import Stage
from .. import __version__
from .cite import cite, STYLE_LABELS
from ..settings import streams as get_streams
from ..util import queries_from_raw
from ..record_ids import identifiers_for, paper_id

PUBMED = "https://pubmed.ncbi.nlm.nih.gov"
DOI_URL = "https://doi.org"


def _slug(text: str) -> str:
    """Filename-safe version of a stream label: lowercased, spaces/punct -> '_'."""
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "stream"

CSV_FIELDS = ["paper_id", "pmid", "pmcid", "doi", "openalex_id",
              "europepmc_id", "sources", "run_ids",
              "title", "authors", "journal", "year",
              "stream", "triage_tag", "pdf_status", "pdf_source", "pdf_path",
              "archived_at", "queries", "citation", "abstract"]
# The Citation tab's export holds references only; the full table above is the
# Library export, so the two do not overlap.
CITATION_CSV_FIELDS = ["stream", "paper_id", "pmid", "doi", "citation"]


class ExportStage(Stage):
    name = "export"

    def readme(self) -> str:
        """A README.md describing the export, bundled inside the .md zip."""
        return (
            "# Evidica export\n\n"
            "These Markdown files were exported from Evidica, **grouped by "
            "stream**. One file per stream (`s1.md`, `s2.md`, …; papers with no "
            "stream go to `unsorted.md`). Only papers with a triage verdict are "
            "included.\n\n"
            "## How each paper is laid out\n\n"
            "```md\n"
            "## [N] Title. #<triage> #<stream>\n"
            "- **Authors:** Last FM, Last FM, et al.\n"
            "- **Journal:** Journal name (Year)\n"
            "- **Evidica ID:** evd_<stable-local-id>\n"
            "- **PMID:** [12345678](https://pubmed.ncbi.nlm.nih.gov/12345678/) (when available)\n"
            "- **DOI:** [10.x/y](https://doi.org/10.x/y)\n"
            "- **OpenAlex:** W123… (when available)\n"
            "- **Europe PMC:** MED:12345678 (when available)\n"
            "- **Sources:** pubmed; europepmc; openalex\n"
            "- **Search Run IDs:** sr_… (when available)\n"
            "- **Query:** the provider-native query that surfaced this paper\n\n"
            "**Abstract:**\n\n"
            "...\n"
            "```\n\n"
            "## Tags\n\n"
            "- **Triage verdict:** `#core`, `#keep`, or `#maybe`\n"
            "- **Stream:** `#<stream-id>`, one per review stream\n\n"
            "This layout round-trips: re-importing these files into Evidica "
            "(**Import from notes**) restores the papers, metadata, tags, and "
            "query provenance.\n\n"
            f"Exported {date.today().isoformat()} · Evidica v{__version__}\n"
        )

    # ---- CSV ----------------------------------------------------------
    def to_csv(self, papers, style="apa", fields=CSV_FIELDS) -> str:
        """CSV of the given papers. `fields` selects columns (default = full set
        incl. per-row query provenance + citation); the web 'quick export' passes
        a briefer list that omits those two."""
        out = io.StringIO()
        w = csv.DictWriter(out, fieldnames=fields)
        w.writeheader()
        refs = self.citations(papers, style) if "citation" in fields else []
        for i, p in enumerate(papers):            # CSV includes ALL papers given
            identity = self._identity_fields(p)
            row = {k: identity.get(k, p.get(k))
                   for k in fields if k not in ("queries", "citation")}
            if "queries" in fields:
                row["queries"] = "; ".join(queries_from_raw(p.get("raw")))
            if "citation" in fields:
                row["citation"] = refs[i]         # a reference per row, in `style`
            w.writerow(row)
        return out.getvalue()

    def _identity_fields(self, p: dict) -> dict:
        ids = identifiers_for(self.db, p)
        provenance = {}
        if hasattr(self.db, "provenance_for"):
            try:
                provenance = self.db.provenance_for(paper_id(p)) or {}
            except Exception:
                provenance = {}
        sources = provenance.get("sources") or p.get("sources") or []
        run_ids = provenance.get("run_ids") or p.get("run_ids") or []
        if isinstance(sources, str):
            sources = [sources]
        if isinstance(run_ids, str):
            run_ids = [run_ids]
        return {
            "paper_id": paper_id(p),
            "pmid": ids.get("pmid"), "pmcid": ids.get("pmcid"),
            "doi": ids.get("doi") or p.get("doi"),
            "openalex_id": ids.get("openalex"),
            "europepmc_id": ids.get("europepmc"),
            "sources": "; ".join(str(x) for x in sources),
            "run_ids": "; ".join(str(x) for x in run_ids),
        }

    # ---- Markdown (one file per stream) -------------------------------
    def to_markdown(self, papers) -> dict:
        """{filename: content}, one .md per stream (papers with no stream go to
        unsorted.md). The layout round-trips through Import/Sync."""
        labels = {s["id"]: (s.get("label") or s["id"]) for s in get_streams()}
        groups: dict[str, list] = {}
        for p in papers:
            if not p.get("triage_tag"):          # No Tag = Drop: only triaged papers
                continue
            groups.setdefault(p.get("stream") or "unsorted", []).append(p)
        files = {}
        order = [s["id"] for s in get_streams()]            # streams in Settings order
        for sid in sorted(groups, key=lambda s: (s == "unsorted",
                                                 order.index(s) if s in order else len(order))):
            ps = groups[sid]
            if sid == "unsorted":
                files["unsorted.md"] = self._render("Unsorted", ps)
                continue
            label = labels.get(sid, sid)
            # filename carries the label when there is one: s2_Surgical-repair.md;
            # plain s2.md when the label is just the id.
            fname = f"{sid}.md" if label == sid else f"{sid}_{_slug(label)}.md"
            files[fname] = self._render(label, ps)
        return files

    def to_pdf(self, papers, font_path=None) -> bytes:
        """The Markdown export (triaged papers, one section per stream) as one PDF:
        #/## headings, '- **Key:** value' lines and paragraphs, a page per stream.
        Links stay clickable; bold markers are dropped."""
        from xml.sax.saxutils import escape
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer
        from ..util import pdf_font

        body = ParagraphStyle("body", fontName=pdf_font(font_path), fontSize=9.5,
                              leading=14, spaceAfter=3)
        item = ParagraphStyle("item", parent=body, leftIndent=10, spaceAfter=1)
        h1 = ParagraphStyle("h1", parent=body, fontSize=18, leading=24, spaceAfter=8)
        h2 = ParagraphStyle("h2", parent=body, fontSize=12, leading=17, spaceBefore=6)
        story = []
        for line in "\n".join(self.to_markdown(papers).values()).splitlines():
            text = escape(line.replace("**", ""), {'"': "&quot;"})
            text = re.sub(r"\[(.+?)\]\((https?://.+)\)$",
                          r'<a href="\2" color="#375a6b">\1</a>', text)
            if line.startswith("# "):
                if story:
                    story.append(PageBreak())
                story.append(Paragraph(text[2:], h1))
            elif line.startswith("## "):
                story.append(Paragraph(text[3:], h2))
            elif line.startswith("- "):
                story.append(Paragraph(text[2:], item))
            elif line.strip() == "---":
                story.append(Spacer(1, 3 * mm))
            elif line.strip():
                story.append(Paragraph(text, body))
        out = io.BytesIO()
        SimpleDocTemplate(out, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                          topMargin=18 * mm, bottomMargin=18 * mm,
                          title="Evidica library export").build(story)
        return out.getvalue()

    def citations(self, papers, style="apa") -> list:
        """One reference per paper, in `style`. BibTeX keys (surname + year) are
        made unique within the export: lee2020, lee2020a, lee2020b, ..."""
        refs = [cite(p, style) for p in papers]
        if style == "bibtex":
            seen: dict[str, int] = {}
            for i, ref in enumerate(refs):
                key = ref[ref.index("{") + 1:ref.index(",")]
                n = seen[key] = seen.get(key, -1) + 1
                if n:   # ponytail: a..z, then 27, 28, ...; plenty for one export
                    suffix = ascii_lowercase[n - 1] if n <= 26 else str(n)
                    refs[i] = ref.replace("{%s," % key, "{%s%s," % (key, suffix), 1)
        return refs

    def to_bibtex(self, papers) -> str:
        """A .bib file of the given papers, keys unique within the file."""
        return "\n\n".join(self.citations(papers, "bibtex")) + "\n"

    def to_markdown_citations_single(self, papers, style="apa") -> str:
        """One markdown document of references, grouped by stream as ## sections
        (BibTeX goes to a .bib file instead: to_bibtex)."""
        labels = {s["id"]: (s.get("label") or s["id"]) for s in get_streams()}
        order = [s["id"] for s in get_streams()]
        groups: dict[str, list] = {}
        for p in papers:
            groups.setdefault(p.get("stream") or "unsorted", []).append(p)
        seq = order + [k for k in groups if k not in order and k != "unsorted"] + ["unsorted"]
        out = [f"# References — {STYLE_LABELS.get(style, style)}", ""]
        for sid in seq:
            ps = groups.get(sid)
            if not ps:
                continue
            out.append(f"## {'Unsorted' if sid == 'unsorted' else labels.get(sid, sid)}")
            out.append("")
            for i, p in enumerate(ps, 1):
                out.append(f"{i}. {cite(p, style)}")
            out.append("")
        return "\n".join(out).rstrip() + "\n"

    def _render(self, title, papers) -> str:
        out = [f"# {title}", "",
               f"**Exported by Evidica:** {date.today().isoformat()}",
               f"**Total:** {len(papers)} papers", "", "---", ""]
        for i, p in enumerate(papers, 1):
            identity = self._identity_fields(p)
            tags = []
            if p.get("triage_tag"):
                tags.append(f"#{p['triage_tag']}")
            if p.get("stream"):
                tags.append(f"#{p['stream']}")
            suffix = (" " + " ".join(tags)) if tags else ""
            out.append(f"## [{i}] {p.get('title') or '(no title)'}{suffix}")
            if p.get("authors"):
                out.append(f"- **Authors:** {p['authors']}")
            journal = (p.get("journal") or "").strip()
            if p.get("year"):
                journal = f"{journal} ({p['year']})".strip()
            if journal:
                out.append(f"- **Journal:** {journal}")
            out.append(f"- **Evidica ID:** {identity['paper_id']}")
            if identity.get("pmid"):
                out.append(f"- **PMID:** [{identity['pmid']}]({PUBMED}/{identity['pmid']}/)")
            if identity.get("pmcid"):
                out.append(f"- **PMCID:** {identity['pmcid']}")
            if identity.get("doi"):
                out.append(f"- **DOI:** [{identity['doi']}]({DOI_URL}/{identity['doi']})")
            if identity.get("openalex_id"):
                out.append(f"- **OpenAlex:** {identity['openalex_id']}")
            if identity.get("europepmc_id"):
                out.append(f"- **Europe PMC:** {identity['europepmc_id']}")
            if identity.get("sources"):
                out.append(f"- **Sources:** {identity['sources']}")
            if identity.get("run_ids"):
                out.append(f"- **Search Run IDs:** {identity['run_ids']}")
            for q in queries_from_raw(p.get("raw")):   # one line per query -> round-trips
                out.append(f"- **Query:** {q}")
            if p.get("abstract"):
                out += ["", "**Abstract:**", "", p["abstract"]]
            out += ["", "---", ""]
        return "\n".join(out).rstrip() + "\n"
