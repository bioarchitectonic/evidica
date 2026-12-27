"""Local PDF evidence retrieval for the Manuscript workspace.

This module does not generate or infer claims. It indexes text that the user
already has permission to upload, then ranks exact PDF passages with BM25-style
lexical retrieval. Every result keeps its source page and line rectangles so the
UI can take the reviewer back to the original evidence.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import re
import sqlite3
import time
from collections import Counter, defaultdict

from .util import sqlite_conn
from pathlib import Path
from typing import Any

try:  # Imported lazily enough that an old environment can show a useful error.
    import pdfplumber
except ImportError:  # pragma: no cover - exercised through support_available()
    pdfplumber = None

try:
    import pypdfium2 as pdfium
except ImportError:  # pragma: no cover - exercised through support_available()
    pdfium = None


MAX_INDEXED_PASSAGES = 200_000
MAX_DIRECT_PDF_BYTES = 100 * 1024 * 1024
_WORD_RE = re.compile(r"[A-Za-z0-9\u0370-\u03ff\u00c0-\u024f]+(?:[-'][A-Za-z0-9\u0370-\u03ff\u00c0-\u024f]+)*")
_SPACE_RE = re.compile(r"\s+")
_DIRECT_SOURCE_RE = re.compile(r"direct:[0-9a-f]{64}")
_DOI_RE = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Z0-9]+", re.I)
_PMID_RE = re.compile(r"\bPMID\s*(?:(?:No\.?|ID)?\s*[:#]?)?\s*(\d{1,9})\b", re.I)
_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "by", "for",
    "from", "had", "has", "have", "in", "into", "is", "it", "its", "of", "on",
    "or", "our", "that", "the", "their", "these", "this", "those", "to", "was",
    "were", "with", "we", "which", "who", "will", "using", "used", "use",
}
_SECTION_NAMES = {
    "abstract": "Abstract", "introduction": "Introduction", "background": "Background",
    "methods": "Methods", "materials and methods": "Methods", "methodology": "Methods",
    "patients and methods": "Methods", "results": "Results", "findings": "Results",
    "discussion": "Discussion", "conclusion": "Conclusion", "conclusions": "Conclusion",
    "limitations": "Limitations", "references": "References", "bibliography": "References",
    "acknowledgments": "Acknowledgments", "acknowledgements": "Acknowledgments",
}


class PdfSupportError(RuntimeError):
    pass


def support_available() -> dict[str, bool]:
    return {"extract": pdfplumber is not None, "render": pdfium is not None}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_file(path: str | Path) -> str:
    """Return the content identity used by immutable Direct PDF Sources."""
    return _sha256_file(Path(path))


def direct_source_id(sha256: str) -> str:
    digest = str(sha256 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("SHA-256 must contain 64 hexadecimal characters.")
    return f"direct:{digest}"


def source_kind(source_id: str) -> str:
    return "direct" if _DIRECT_SOURCE_RE.fullmatch(str(source_id or "")) else "library"


def normalize_text(value: Any) -> str:
    text = str(value or "").replace("\u00ad", "")
    text = re.sub(r"(?<=\w)-\s+(?=\w)", "", text)
    return _SPACE_RE.sub(" ", text).strip()


def _trim_doi(value: str) -> str:
    doi = str(value or "").strip().rstrip(".,;:")
    # A sentence-closing parenthesis is not part of the DOI; balanced DOI
    # parentheses (which are valid) remain intact.
    while doi.endswith(")") and doi.count(")") > doi.count("("):
        doi = doi[:-1].rstrip(".,;:")
    return doi


def extract_pdf_metadata(path: str | Path) -> dict:
    """Suggest citation metadata without semantic inference or network access.

    Title, author, and year come only from PDF Info. DOI and PMID are accepted
    only when their explicit identifier patterns occur in the first two pages.
    Every returned value remains an unconfirmed suggestion for the user.
    """
    if pdfplumber is None:
        raise PdfSupportError("PDF extraction support is not installed. Relaunch Evidica to set it up.")
    suggestion = {
        "title": "", "authors": "", "year": None, "journal": "",
        "doi": None, "detected_pmid": None,
    }
    try:
        with pdfplumber.open(str(path)) as pdf:
            raw_info = dict(getattr(pdf, "metadata", None) or {})
            info = {str(key).lstrip("/").lower(): value
                    for key, value in raw_info.items()}
            suggestion["title"] = normalize_text(info.get("title"))
            suggestion["authors"] = normalize_text(info.get("author"))
            date_value = " ".join(str(info.get(key) or "")
                                  for key in ("creationdate", "moddate"))
            match = re.search(r"(?:D:)?((?:18|19|20|21)\d{2})", date_value)
            if match:
                suggestion["year"] = int(match.group(1))

            first_pages: list[str] = []
            for page in pdf.pages[:2]:
                try:
                    first_pages.append(page.extract_text() or "")
                except Exception:
                    # Metadata suggestions are optional. One malformed text
                    # stream must not prevent the PDF from being indexed later.
                    continue
            opening_text = "\n".join(first_pages)
            doi_match = _DOI_RE.search(opening_text)
            if doi_match:
                suggestion["doi"] = _trim_doi(doi_match.group(0)) or None
            pmid_match = _PMID_RE.search(opening_text)
            if pmid_match:
                suggestion["detected_pmid"] = pmid_match.group(1)
    except Exception as exc:
        raise PdfSupportError(f"This PDF's metadata could not be read: {exc}") from exc
    return suggestion


def tokenize(value: Any) -> list[str]:
    return [t.lower() for t in _WORD_RE.findall(normalize_text(value))
            if len(t) > 1 and t.lower() not in _STOPWORDS]


def _section_heading(text: str) -> str | None:
    cleaned = re.sub(r"^[\dIVXivx.\s]+", "", text.strip()).strip(" :.-").lower()
    if cleaned in _SECTION_NAMES:
        return _SECTION_NAMES[cleaned]
    return None


def _bbox(item: dict, page_width: float, page_height: float) -> dict | None:
    try:
        x0, x1 = float(item["x0"]), float(item["x1"])
        top, bottom = float(item["top"]), float(item["bottom"])
    except (KeyError, TypeError, ValueError):
        return None
    x0, x1 = max(0.0, x0), min(page_width, x1)
    top, bottom = max(0.0, top), min(page_height, bottom)
    if x1 <= x0 or bottom <= top:
        return None
    return {"x0": round(x0, 3), "top": round(top, 3),
            "x1": round(x1, 3), "bottom": round(bottom, 3)}


def _page_lines(page) -> list[dict]:
    """Return ordered text lines with PDF-point rectangles.

    Words are taken in content-stream order (use_text_flow), which is column
    order for two-column journals, and a line breaks on a large horizontal gap
    so the two columns never merge into one line. extract_text_lines() groups
    by y instead, which interleaved the columns and, at its default
    x_tolerance, dropped the spaces in tightly set fonts (Boyd 2023, p.10).
    It stays as the fallback for a page where the word pass yields nothing.
    """
    width, height = float(page.width), float(page.height)
    lines: list[dict] = []
    words = page.extract_words(x_tolerance=2, y_tolerance=3,
                               keep_blank_chars=False, use_text_flow=True) or []
    current: list[dict] = []

    def flush() -> None:
        if not current:
            return
        text = normalize_text(" ".join(str(w.get("text") or "") for w in current))
        boxes = [_bbox(w, width, height) for w in current]
        boxes = [b for b in boxes if b]
        if text and boxes:
            lines.append({
                "text": text,
                "box": {"x0": min(b["x0"] for b in boxes),
                        "top": min(b["top"] for b in boxes),
                        "x1": max(b["x1"] for b in boxes),
                        "bottom": max(b["bottom"] for b in boxes)},
            })
        current.clear()

    for word in words:
        box = _bbox(word, width, height)
        if not box:
            continue
        if current:
            prev = _bbox(current[-1], width, height)
            same_line = prev and abs(box["top"] - prev["top"]) <= 3.2
            reasonable_gap = prev and (box["x0"] - prev["x1"]) <= width * 0.12
            if not (same_line and reasonable_gap):
                flush()
        current.append(word)
    flush()
    if lines:
        return lines

    try:
        raw = page.extract_text_lines(layout=False, strip=True, return_chars=True) or []
    except (AttributeError, TypeError):
        raw = []
    for item in raw:
        text = normalize_text(item.get("text"))
        box = _bbox(item, width, height)
        if text and box:
            lines.append({"text": text, "box": box})
    return lines


def _passages_from_page(page, page_number: int, section: str = "") -> tuple[list[dict], str]:
    width, height = float(page.width), float(page.height)
    lines = _page_lines(page)
    out: list[dict] = []
    block: list[dict] = []
    order = 0
    last_box: dict | None = None

    def flush() -> None:
        nonlocal order, block
        if not block:
            return
        text = normalize_text(" ".join(x["text"] for x in block))
        toks = tokenize(text)
        if len(text) >= 24 and len(toks) >= 3 and section != "References":
            order += 1
            out.append({
                "page": page_number,
                "passage_order": order,
                "section": section,
                "text": text,
                "normalized": " ".join(toks),
                "boxes": [x["box"] for x in block],
                "page_width": width,
                "page_height": height,
                "token_count": len(toks),
            })
        block = []

    for line in lines:
        text, box = line["text"], line["box"]
        heading = _section_heading(text)
        if heading:
            flush()
            section = heading
            last_box = box
            continue
        new_flow = False
        if last_box is not None:
            line_h = max(4.0, last_box["bottom"] - last_box["top"])
            vertical_gap = box["top"] - last_box["bottom"]
            # A negative jump usually means the extractor moved to a new column.
            if vertical_gap < -5 or vertical_gap > max(14.0, line_h * 1.7):
                new_flow = True
            if abs(box["x0"] - last_box["x0"]) > width * 0.28 and vertical_gap < line_h:
                new_flow = True
        if block and (new_flow or len(block) >= 6
                      or sum(len(x["text"]) for x in block) + len(text) > 760):
            flush()
        block.append(line)
        last_box = box
    flush()
    return out, section


def extract_pdf_passages(path: str | Path) -> tuple[list[dict], int]:
    if pdfplumber is None:
        raise PdfSupportError("PDF extraction support is not installed. Relaunch Evidica to set it up.")
    passages: list[dict] = []
    section = ""
    try:
        with pdfplumber.open(str(path)) as pdf:
            page_count = len(pdf.pages)
            for number, page in enumerate(pdf.pages, 1):
                page_passages, section = _passages_from_page(page, number, section)
                passages.extend(page_passages)
    except Exception as exc:
        raise PdfSupportError(f"This PDF could not be read: {exc}") from exc
    return passages, page_count


def render_pdf_page(path: str | Path, page_number: int, scale: float = 1.65) -> bytes:
    if pdfium is None:
        raise PdfSupportError("PDF page rendering support is not installed. Relaunch Evidica to set it up.")
    document = None
    page = None
    try:
        document = pdfium.PdfDocument(str(path))
        if page_number < 1 or page_number > len(document):
            raise PdfSupportError("PDF page is outside the document range.")
        page = document[page_number - 1]
        image = page.render(scale=scale).to_pil()
        buf = io.BytesIO()
        image.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    except PdfSupportError:
        raise
    except Exception as exc:
        raise PdfSupportError(f"This PDF page could not be rendered: {exc}") from exc
    finally:
        if page is not None:
            page.close()
        if document is not None:
            document.close()


_INDEX_SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    pmid          TEXT PRIMARY KEY,
    original_name TEXT,
    stored_path   TEXT NOT NULL,
    sha256        TEXT NOT NULL,
    file_size     INTEGER NOT NULL,
    page_count    INTEGER NOT NULL DEFAULT 0,
    passage_count INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL,
    error         TEXT,
    indexed_at    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS passages (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    pmid          TEXT NOT NULL,
    page          INTEGER NOT NULL,
    passage_order INTEGER NOT NULL,
    section       TEXT,
    text_original TEXT NOT NULL,
    text_search   TEXT NOT NULL,
    boxes_json    TEXT NOT NULL,
    page_width    REAL NOT NULL,
    page_height   REAL NOT NULL,
    token_count   INTEGER NOT NULL,
    UNIQUE(pmid,page,passage_order)
);
CREATE INDEX IF NOT EXISTS idx_evidence_passage_pmid ON passages(pmid);
"""


class EvidenceIndex:
    """A rebuildable SQLite index kept separate from the canonical library DB."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.fts_available = False
        self.init()

    def conn(self):
        return sqlite_conn(self.path)

    def init(self) -> None:
        with self.conn() as c:
            c.executescript(_INDEX_SCHEMA)
            try:
                c.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS passages_fts
                             USING fts5(passage_id UNINDEXED,pmid UNINDEXED,text_search,
                                        tokenize='unicode61 remove_diacritics 2')""")
                self.fts_available = True
            except sqlite3.OperationalError:
                self.fts_available = False

    def clear(self) -> None:
        with self.conn() as c:
            c.execute("DELETE FROM passages")
            c.execute("DELETE FROM documents")
            if self.fts_available:
                c.execute("DELETE FROM passages_fts")

    def clear_library(self) -> None:
        """Clear derived Library entries while preserving Direct PDF Sources."""
        with self.conn() as c:
            if self.fts_available:
                c.execute("DELETE FROM passages_fts WHERE pmid NOT LIKE 'direct:%'")
            c.execute("DELETE FROM passages WHERE pmid NOT LIKE 'direct:%'")
            c.execute("DELETE FROM documents WHERE pmid NOT LIKE 'direct:%'")

    def document(self, pmid: str) -> dict | None:
        with self.conn() as c:
            row = c.execute("SELECT * FROM documents WHERE pmid=?", (pmid,)).fetchone()
        if not row:
            return None
        out = dict(row)
        out["source_id"] = out["pmid"]
        out["source_kind"] = source_kind(out["pmid"])
        return out

    def drop_passages(self, pmid: str) -> None:
        with self.conn() as c:
            if self.fts_available:
                c.execute("DELETE FROM passages_fts WHERE pmid=?", (pmid,))
            c.execute("DELETE FROM passages WHERE pmid=?", (pmid,))

    def documents(self) -> dict[str, dict]:
        with self.conn() as c:
            rows = c.execute("SELECT * FROM documents").fetchall()
        out = {}
        for row in rows:
            item = dict(row)
            item["source_id"] = item["pmid"]
            item["source_kind"] = source_kind(item["pmid"])
            out[item["pmid"]] = item
        return out

    def passage(self, passage_id: int) -> dict | None:
        with self.conn() as c:
            row = c.execute("SELECT * FROM passages WHERE id=?", (int(passage_id),)).fetchone()
        if not row:
            return None
        out = dict(row)
        out["boxes"] = json.loads(out.pop("boxes_json") or "[]")
        out["source_id"] = out["pmid"]
        out["source_kind"] = source_kind(out["pmid"])
        return out

    def mark(self, pmid: str, path: str | Path, *, original_name: str = "",
             status: str, error: str = None, page_count: int = 0,
             passage_count: int = 0) -> dict:
        path = Path(path)
        data_hash = _sha256_file(path) if path.exists() else ""
        size = path.stat().st_size if path.exists() else 0
        with self.conn() as c:
            c.execute(
                """INSERT INTO documents
                   (pmid,original_name,stored_path,sha256,file_size,page_count,
                    passage_count,status,error,indexed_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(pmid) DO UPDATE SET
                     original_name=excluded.original_name,stored_path=excluded.stored_path,
                     sha256=excluded.sha256,file_size=excluded.file_size,
                     page_count=excluded.page_count,passage_count=excluded.passage_count,
                     status=excluded.status,error=excluded.error,indexed_at=excluded.indexed_at""",
                (pmid, original_name, str(path), data_hash, size, int(page_count),
                 int(passage_count), status, error, time.time()),
            )
        return self.document(pmid)

    def replace(self, pmid: str, path: str | Path, passages: list[dict],
                page_count: int, original_name: str = "") -> dict:
        path = Path(path)
        data_hash = _sha256_file(path)
        now = time.time()
        status = "ready" if passages else "needs_ocr"
        error = None if passages else "No searchable text was found. This PDF may need OCR."
        with self.conn() as c:
            if self.fts_available:
                c.execute("DELETE FROM passages_fts WHERE pmid=?", (pmid,))
            c.execute("DELETE FROM passages WHERE pmid=?", (pmid,))
            for p in passages:
                cur = c.execute(
                    """INSERT INTO passages
                       (pmid,page,passage_order,section,text_original,text_search,
                        boxes_json,page_width,page_height,token_count)
                       VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (pmid, p["page"], p["passage_order"], p.get("section") or "",
                     p["text"], p["normalized"], json.dumps(p.get("boxes") or []),
                     p["page_width"], p["page_height"], p["token_count"]),
                )
                if self.fts_available:
                    c.execute("INSERT INTO passages_fts(passage_id,pmid,text_search) VALUES (?,?,?)",
                              (cur.lastrowid, pmid, p["normalized"]))
            c.execute(
                """INSERT INTO documents
                   (pmid,original_name,stored_path,sha256,file_size,page_count,
                    passage_count,status,error,indexed_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(pmid) DO UPDATE SET
                     original_name=excluded.original_name,stored_path=excluded.stored_path,
                     sha256=excluded.sha256,file_size=excluded.file_size,
                     page_count=excluded.page_count,passage_count=excluded.passage_count,
                     status=excluded.status,error=excluded.error,indexed_at=excluded.indexed_at""",
                (pmid, original_name, str(path), data_hash, path.stat().st_size,
                 int(page_count), len(passages), status, error, now),
            )
        return self.document(pmid)

    @staticmethod
    def _eligible_sources(c: sqlite3.Connection, source_ids) -> None:
        """Build a connection-local allowlist before applying candidate limits.

        Archived and linked Direct passages intentionally remain in the durable
        index. Filtering only after a global LIMIT lets those hidden rows crowd
        active evidence out, so both retrieval paths join this temporary table
        before ranking or truncation.
        """
        c.execute("CREATE TEMP TABLE eligible_sources (source_id TEXT PRIMARY KEY)")
        c.executemany(
            "INSERT OR IGNORE INTO eligible_sources(source_id) VALUES (?)",
            ((str(source_id),) for source_id in source_ids),
        )

    def _fts_candidates(self, terms: list[str], limit: int,
                        source_ids) -> list[dict]:
        expression = " OR ".join(f'"{t.replace(chr(34), chr(34) * 2)}"' for t in terms)
        with self.conn() as c:
            self._eligible_sources(c, source_ids)
            rows = c.execute(
                """SELECT p.*,bm25(passages_fts) AS lexical_score
                   FROM passages_fts
                   JOIN passages p ON p.id=passages_fts.passage_id
                   JOIN eligible_sources e ON e.source_id=p.pmid
                   WHERE passages_fts MATCH ?
                   ORDER BY bm25(passages_fts)
                   LIMIT ?""",
                (expression, int(limit)),
            ).fetchall()
        return [dict(r) for r in rows]

    def _python_candidates(self, terms: list[str], limit: int,
                           source_ids) -> list[dict]:
        with self.conn() as c:
            self._eligible_sources(c, source_ids)
            rows = [dict(r) for r in c.execute(
                """SELECT p.* FROM passages p
                   JOIN eligible_sources e ON e.source_id=p.pmid
                   ORDER BY p.id LIMIT ?""", (MAX_INDEXED_PASSAGES,))]
        if not rows:
            return []
        token_rows = [r["text_search"].split() for r in rows]
        n = len(rows)
        df = Counter(t for toks in token_rows for t in set(toks) if t in terms)
        avgdl = sum(len(x) for x in token_rows) / max(1, n)
        scored = []
        for row, toks in zip(rows, token_rows):
            counts = Counter(toks)
            score = 0.0
            for term in terms:
                f = counts.get(term, 0)
                if not f:
                    continue
                idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
                denom = f + 1.5 * (1 - 0.75 + 0.75 * len(toks) / max(1.0, avgdl))
                score += idf * (f * 2.5) / denom
            if score:
                row["lexical_score"] = score
                scored.append(row)
        scored.sort(key=lambda r: -r["lexical_score"])
        return scored[:limit]

    def search(self, query: str, paper_lookup: dict[str, dict], limit: int = 8) -> list[dict]:
        terms = list(dict.fromkeys(tokenize(query)))[:32]
        if len(terms) < 2 or not paper_lookup:
            return []
        candidate_limit = max(120, int(limit) * 30)
        source_ids = tuple(paper_lookup)
        try:
            candidates = (self._fts_candidates(terms, candidate_limit, source_ids)
                          if self.fts_available else
                          self._python_candidates(terms, candidate_limit, source_ids))
        except sqlite3.OperationalError:
            candidates = self._python_candidates(terms, candidate_limit, source_ids)
        if not candidates:
            return []

        # FTS5 returns negative BM25 values; the pure-Python fallback returns positive.
        magnitudes = [abs(float(r.get("lexical_score") or 0.0)) for r in candidates]
        best = max(magnitudes) or 1.0
        query_set = set(terms)
        docs = self.documents()
        ranked = []
        for rank, row in enumerate(candidates, 1):
            paper = paper_lookup.get(row["pmid"])
            if not paper:
                continue
            passage_tokens = set(str(row["text_search"] or "").split())
            matched = [t for t in terms if t in passage_tokens]
            if not matched:
                continue
            meta_tokens = set(tokenize(f"{paper.get('title','')} {paper.get('abstract','')}"))
            meta_coverage = len(query_set & meta_tokens) / max(1, len(query_set))
            body_norm = abs(float(row.get("lexical_score") or 0.0)) / best
            relevance = 0.84 * body_norm + 0.16 * meta_coverage
            coverage = len(set(matched)) / max(1, len(query_set))
            if relevance >= 0.72 and coverage >= 0.28:
                strength = "High relevance"
            elif relevance >= 0.36 or coverage >= 0.25:
                strength = "Relevant"
            else:
                strength = "Possible match"
            item = dict(row)
            boxes_json = item.pop("boxes_json", "[]")
            text_original = item.pop("text_original", "")
            item.update({
                "rank": rank, "relevance": round(relevance, 6), "strength": strength,
                "matched_terms": matched[:8], "query_coverage": round(coverage, 4),
                "source_id": row["pmid"],
                "source_kind": paper.get("source_kind") or source_kind(row["pmid"]),
                "title": paper.get("title") or "Untitled",
                "authors": paper.get("authors") or "",
                "journal": paper.get("journal") or "",
                "year": paper.get("year"), "doi": paper.get("doi"),
                "document_sha256": (docs.get(row["pmid"]) or {}).get("sha256", ""),
                "boxes": json.loads(boxes_json or "[]"),
                "text": text_original,
            })
            ranked.append(item)

        ranked.sort(key=lambda r: (-r["relevance"], r["rank"]))
        selected: list[dict] = []
        per_paper: defaultdict[str, int] = defaultdict(int)
        page_orders: defaultdict[tuple[str, int], list[int]] = defaultdict(list)
        for item in ranked:
            if per_paper[item["pmid"]] >= 2:
                continue
            key = (item["pmid"], int(item["page"]))
            if any(abs(int(item["passage_order"]) - order) <= 1 for order in page_orders[key]):
                continue
            per_paper[item["pmid"]] += 1
            page_orders[key].append(int(item["passage_order"]))
            selected.append(item)
            if len(selected) >= limit:
                break
        for rank, item in enumerate(selected, 1):
            item["rank"] = rank
            # The historical database column remains named pmid for a
            # migration-free derived index. Public evidence is generic: every
            # item has source_id/source_kind and only Library items have PMID.
            if item["source_kind"] == "direct":
                item["pmid"] = None
        return selected


def index_pdf(index: EvidenceIndex, pmid: str, path: str | Path,
              original_name: str = "") -> dict:
    path = Path(path)
    index.drop_passages(pmid)
    index.mark(pmid, path, original_name=original_name, status="indexing")
    try:
        passages, page_count = extract_pdf_passages(path)
        return index.replace(pmid, path, passages, page_count, original_name)
    except Exception as exc:
        index.mark(pmid, path, original_name=original_name, status="failed", error=str(exc))
        raise
