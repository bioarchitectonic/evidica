"""Small shared helpers, including the fixes for your documented v2.0 bugs."""
from contextlib import contextmanager
import json
import re
import socket
import sqlite3
from typing import Optional

_YEAR_RE = re.compile(r"\b(18|19|20)\d{2}\b")
PDF_MAGIC = b"%PDF-"


@contextmanager
def sqlite_conn(path: str, *, foreign_keys: bool = False):
    """One connection shape for all three databases (library, index, manuscript).

    timeout + WAL let background search/download threads and the web UI read and
    write concurrently without spurious "database is locked".
    """
    c = sqlite3.connect(path, timeout=30)
    c.row_factory = sqlite3.Row
    if foreign_keys:
        c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=30000")
    try:
        yield c
        c.commit()
    finally:
        c.close()


def queries_from_raw(raw) -> list:
    """Pull the query-provenance list out of a paper's `raw` JSON string (the DB
    stores `raw` as JSON). Single source of truth for db + export. [] on
    missing/garbage."""
    try:
        return list(json.loads(raw or "{}").get("queries", []) or [])
    except Exception:
        return []


def parse_year(value) -> Optional[int]:
    """Year extraction. Fixes the 'publication year parsing' bug:
    handles MedlineDate strings like '2019-2020' or 'Spring 2018'."""
    if value is None:
        return None
    m = _YEAR_RE.search(str(value))
    return int(m.group()) if m else None


def looks_like_pdf(content: bytes) -> bool:
    """True only for a real PDF. Fixes the 'HTML/CAPTCHA saved as PDF' bug:
    error/landing pages don't start with the %PDF magic header, and real
    papers are never a few hundred bytes."""
    if not content or len(content) < 2048:
        return False
    head = content.lstrip()[:1024].lower()
    if b"<html" in head or b"<!doctype" in head or b"captcha" in head:
        return False
    return content.lstrip()[:5] == PDF_MAGIC


def find_free_port(preferred: int, host: str = "127.0.0.1", tries: int = 20) -> int:
    """Return `preferred` if it's free, else the next free port after it.

    Lets Evidica start even when another app already holds the preferred port
    (the common "address already in use" failure). Falls back to `preferred`
    if nothing in the range is free, so uvicorn surfaces a clear error.
    """
    for p in range(preferred, preferred + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, p))
                return p
            except OSError:
                continue
    return preferred


def pdf_font(font_path=None) -> str:
    """Register the bundled Korean-capable font with reportlab for PDF exports and
    return its name; without the file, fall back to a built-in CID font."""
    from pathlib import Path
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfbase.ttfonts import TTFont
    if font_path and Path(font_path).is_file():
        pdfmetrics.registerFont(TTFont("EvidicaKR", str(font_path)))
        return "EvidicaKR"
    pdfmetrics.registerFont(UnicodeCIDFont("HYSMyeongJo-Medium"))
    return "HYSMyeongJo-Medium"


def instance_id() -> str:
    """Short id of this Evidica install folder (sent as `X-Evidica-Instance`).

    Several copies of Evidica can live side by side; a relaunch must only reuse a
    server started from the same folder, or edits to one copy never show up.
    """
    import hashlib
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    return hashlib.sha1(str(root).encode("utf-8")).hexdigest()[:12]


def find_running_evidica(start: int, host: str = "127.0.0.1", tries: int = 12) -> Optional[int]:
    """Return the port of this folder's Evidica already serving near `start`, else None.

    Lets a relaunch reuse the running instance instead of stacking another copy
    on the next free port. Matches on `X-Evidica-Instance`, so other apps, and
    Evidica copies in other folders, are skipped.
    """
    import urllib.request
    for p in range(start, start + tries):
        try:
            with urllib.request.urlopen(f"http://{host}:{p}/api/stats",
                                        timeout=0.3) as r:
                if r.headers.get("X-Evidica-Instance") == instance_id():
                    return p
        except Exception:
            continue
    return None
