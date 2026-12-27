"""FastAPI app: everything the dashboard needs, no terminal required.

Run it with the double-click launcher (start_mac.command / start_windows.bat)
or `python -m evidica.cli serve`. All actions (search, triage sync, download)
happen through the UI; long downloads run as background jobs with progress.
"""
from contextlib import closing
import threading
import uuid
import shutil
import sqlite3
import sys
import platform
import subprocess
import zipfile
import hashlib
import os
import re
from urllib.parse import unquote
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.responses import (HTMLResponse, JSONResponse, FileResponse,
                               StreamingResponse, Response)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from .. import __version__
from .. import stats as stats_kb          # offline stats-method detector + cards
                                          # (aliased: /api/stats route shadows the name)
from ..pipeline import Pipeline
from ..models import PdfStatus
from ..identity import normalize_identifier
from ..search import ProviderError
from ..config import (TRIAGE_TAGS, PDF_DIR, INDEX_DB_PATH,
                      MANUSCRIPT_DB_PATH, WORK_DIR)
from ..evidence import (EvidenceIndex, PdfSupportError, extract_pdf_metadata,
                        index_pdf, render_pdf_page, sha256_file,
                        support_available)
from ..manuscript import ManuscriptStore, RevisionConflict
from ..evidence_chain import (ACTOR_ROLES, EVIDENCE_ROLES, EvidenceChainConflict,
                              EvidenceChainError, EvidenceChainNotFound,
                              EvidenceChainStore, evidence_chain_markdown,
                              evidence_chain_pdf, evidence_chain_zip)
from ..util import instance_id, looks_like_pdf
from ..settings import (effective as settings_effective, public as settings_public,
                        save as settings_save)
from ..stages.search import SearchMaintenanceConflict
from ..stages.sync import reset_state as reset_sync_state

app = FastAPI(title="Evidica")
pipe = Pipeline()
evidence_index = EvidenceIndex(INDEX_DB_PATH)
manuscripts = ManuscriptStore(MANUSCRIPT_DB_PATH)
evidence_chain = EvidenceChainStore(manuscripts)
HERE = Path(__file__).parent
# The UI fonts ship with Evidica (assets/fonts, SIL OFL 1.1): no font CDN.
app.mount("/fonts", StaticFiles(directory=HERE.parent / "assets" / "fonts"), name="fonts")
KR_FONT = HERE.parent / "assets" / "fonts" / "NotoSansKR-Regular.ttf"   # PDF exports
JOBS: dict[str, dict] = {}
EVIDENCE_FILE_HASH_CACHE: dict[str, tuple[int, int, str]] = {}

# Cap for the Library view; the UI shows a notice when a query hits it.
LIBRARY_LIMIT = 10000
MAX_PDF_BYTES = 100 * 1024 * 1024


INSTANCE_ID = instance_id()


@app.middleware("http")
async def _no_store(request, call_next):
    # The dashboard reflects live data; never let the browser serve a stale copy
    # (e.g. showing papers again after the library was cleared and the page
    # reloaded).
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Evidica"] = __version__
    response.headers["X-Evidica-Instance"] = INSTANCE_ID   # lets a relaunch find this folder's server
    return response


def _remove_db_files(db_path: Path):
    """Remove a SQLite db plus its WAL/SHM sidecars, so no leftover write-ahead
    log can shadow a freshly cleared or restored database."""
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_path) + suffix)
        if p.exists():
            p.unlink()


def _backup_db(prefix: str = "evidica"):
    """Checkpoint the WAL and copy the DB to backups/evidica_<stamp>.db.
    Returns the backup path (or None if there's no DB yet). This is the single
    undo point for destructive actions: clearing the library and importing."""
    db_path = Path(pipe.db.path)
    if not db_path.exists():
        return None
    with pipe.db.conn() as c:
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    backup_dir = db_path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = backup_dir / f"{prefix}_{stamp}.db"
    suffix = 1
    while backup_path.exists():
        backup_path = backup_dir / f"{prefix}_{stamp}_{suffix}.db"
        suffix += 1
    shutil.copy2(db_path, backup_path)
    return backup_path


def _vault_info(raw: str) -> dict:
    """Normalize a vault path (expand ~, strip) and report whether it exists and
    how many markdown files it holds, so the UI can confirm a folder is right
    before syncing instead of finding out when sync says 'vault not found'."""
    raw = (raw or "").strip()
    if not raw:
        return {"path": "", "exists": False, "md_count": 0}
    p = Path(raw).expanduser()
    exists = p.is_dir()
    md_count = sum(1 for _ in p.rglob("*.md")) if exists else 0
    return {"path": str(p), "exists": exists, "md_count": md_count}


def _choose_folder(prompt: str = "Select your Obsidian vault folder"):
    """Open the OS native folder picker and return the chosen path, or None if the
    user cancelled. Raises RuntimeError if no picker is available. Evidica runs
    locally, so the dialog appears on the user's own desktop and they pick
    the folder instead of hand-typing a path."""
    system = platform.system()
    try:
        if system == "Darwin":
            script = ('POSIX path of (choose folder with prompt "%s")'
                      % prompt.replace('"', "'"))
            r = subprocess.run(["osascript", "-e", script],
                               capture_output=True, text=True, timeout=300)
            if r.returncode != 0:
                if "-128" in (r.stderr or ""):           # user pressed Cancel
                    return None
                raise RuntimeError((r.stderr or "osascript failed").strip())
            return r.stdout.strip()
        if system == "Windows":
            ps = ("Add-Type -AssemblyName System.Windows.Forms;"
                  "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
                  "$d.Description=%r;"
                  "if($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK)"
                  "{[Console]::Out.Write($d.SelectedPath)}" % prompt)
            r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps],
                               capture_output=True, text=True, timeout=300)
            return (r.stdout or "").strip() or None
        if shutil.which("zenity"):                       # common Linux dialog
            r = subprocess.run(["zenity", "--file-selection", "--directory",
                                "--title", prompt],
                               capture_output=True, text=True, timeout=300)
            return (r.stdout or "").strip() or None
        # last resort: tkinter in a child process (so Tk owns its own main thread)
        code = ("import tkinter, tkinter.filedialog as fd;"
                "r=tkinter.Tk(); r.withdraw();"
                "print(fd.askdirectory(title=%r) or '')" % prompt)
        r = subprocess.run([sys.executable, "-c", code],
                           capture_output=True, text=True, timeout=300)
        lines = [ln for ln in (r.stdout or "").splitlines() if ln.strip()]
        return lines[-1].strip() if lines else None
    except FileNotFoundError as exc:
        raise RuntimeError(f"no folder picker available on this system ({exc})")
    except subprocess.TimeoutExpired:
        raise RuntimeError("the folder picker timed out")


def _choose_save_path(default_name: str, default_dir: Optional[Path] = None):
    """Open the OS native SAVE dialog (filename + location in one panel) and
    return the chosen full path, or None if cancelled. RuntimeError if none.
    default_dir is the folder the dialog opens in (created if missing)."""
    system = platform.system()
    if default_dir:
        default_dir.mkdir(parents=True, exist_ok=True)
    try:
        if system == "Darwin":
            where = ""
            if default_dir:
                quoted = str(default_dir).replace("\\", "\\\\").replace('"', '\\"')
                where = ' default location (POSIX file "%s")' % quoted
            script = ('POSIX path of (choose file name with prompt '
                      '"Save export as" default name "%s"%s)'
                      % (default_name.replace('"', "'"), where))
            r = subprocess.run(["osascript", "-e", script],
                               capture_output=True, text=True, timeout=300)
            if r.returncode != 0:
                if "-128" in (r.stderr or ""):
                    return None
                raise RuntimeError((r.stderr or "osascript failed").strip())
            return r.stdout.strip()
        if system == "Windows":
            ps = ("Add-Type -AssemblyName System.Windows.Forms;"
                  "$d=New-Object System.Windows.Forms.SaveFileDialog;"
                  "$d.FileName=%r;" % default_name)
            if default_dir:
                ps += "$d.InitialDirectory='%s';" % str(default_dir).replace("'", "''")
            ps += ("if($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK)"
                   "{[Console]::Out.Write($d.FileName)}")
            r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps],
                               capture_output=True, text=True, timeout=300)
            return (r.stdout or "").strip() or None
        if shutil.which("zenity"):
            r = subprocess.run(["zenity", "--file-selection", "--save",
                                "--confirm-overwrite", "--filename",
                                str(default_dir / default_name) if default_dir else default_name],
                               capture_output=True, text=True, timeout=300)
            return (r.stdout or "").strip() or None
        code = ("import tkinter, tkinter.filedialog as fd;"
                "r=tkinter.Tk(); r.withdraw();"
                "print(fd.asksaveasfilename(initialfile=%r, initialdir=%r) or '')"
                % (default_name, str(default_dir) if default_dir else ""))
        r = subprocess.run([sys.executable, "-c", code],
                           capture_output=True, text=True, timeout=300)
        lines = [ln for ln in (r.stdout or "").splitlines() if ln.strip()]
        return lines[-1].strip() if lines else None
    except FileNotFoundError as exc:
        raise RuntimeError(f"no save dialog available on this system ({exc})")
    except subprocess.TimeoutExpired:
        raise RuntimeError("the save dialog timed out")


class SearchReq(BaseModel):
    query: str
    stream: Optional[str] = None
    retmax: int = 300
    engine: Optional[str] = "pubmed"       # pubmed, openalex, or europepmc


class DownloadReq(BaseModel):
    triage: Optional[str] = None
    stream: Optional[str] = None
    limit: Optional[int] = None
    pmids: Optional[list[str]] = None


class CiteExportReq(BaseModel):
    pmids: Optional[list[str]] = None
    stream: Optional[str] = None
    triage: Optional[str] = None
    search: Optional[str] = None
    style: str = "apa"


class StreamReq(BaseModel):
    id: str
    label: str
    color: str


class SettingsReq(BaseModel):
    contact_email: Optional[str] = None
    ncbi_api_key: Optional[str] = None
    openalex_api_key: Optional[str] = None
    obsidian_vault: Optional[str] = None
    builder_name: Optional[str] = None
    dedication: Optional[str] = None
    search_streams: Optional[list[StreamReq]] = None
    search_engine: Optional[str] = None
    search_provider_enabled: Optional[dict[str, bool]] = None
    evidence_actor_name: Optional[str] = None
    evidence_actor_role: Optional[str] = None


class SearchPlanItemReq(BaseModel):
    provider: str
    query: str = ""
    enabled: bool = True
    limit: int = 300
    result_limit: Optional[int] = None
    draft_unverified: bool = False


class SearchPlanReq(BaseModel):
    plan_id: Optional[str] = None
    stream: Optional[str] = None
    name: Optional[str] = None
    plans: list[SearchPlanItemReq]


class SearchRunReq(BaseModel):
    plan_id: Optional[str] = None
    stream: Optional[str] = None
    providers: Optional[list[str]] = None


class DedupDecisionReq(BaseModel):
    candidate_id: str
    decision: str
    resolved_paper_id: Optional[str] = None
    decided_by: Optional[str] = None
    note: Optional[str] = None


class RestoreReq(BaseModel):
    backup: str


class ManuscriptReq(BaseModel):
    title: str = ""
    body: str = ""
    citation_style: str = "apa"
    revision: Optional[int] = None


class EvidenceReq(BaseModel):
    text: str
    limit: int = 8


class EvidenceGroupCreateReq(BaseModel):
    start: int
    end: int
    revision: int
    label: str = ""


class EvidenceGroupPatchReq(BaseModel):
    revision: int
    label: Optional[str] = None
    archived: Optional[bool] = None


class EvidenceGroupReanchorReq(BaseModel):
    start: int
    end: int
    revision: int


class EvidenceGroupSearchReq(BaseModel):
    query: str = ""
    limit: int = 8
    revision: int


class EvidenceGroupAttachReq(BaseModel):
    search_run_id: str
    source_id: str
    passage_id: int
    evidence_role: str = "Unclassified"
    note: str = ""
    revision: int


class EvidenceLinkPatchReq(BaseModel):
    revision: int
    evidence_role: Optional[str] = None
    note: Optional[str] = None


class EvidenceGroupRevisionReq(BaseModel):
    revision: int


class CitationRepairReq(BaseModel):
    start: int
    end: int
    revision: int


class ManuscriptCitationReq(BaseModel):
    passage_id: int


class LibraryArchiveReq(BaseModel):
    pmids: list[str]
    archived: bool


class DirectArchiveReq(BaseModel):
    source_ids: list[str]
    archived: bool


class DirectSourcePatchReq(BaseModel):
    title: Optional[str] = None
    authors: Optional[str] = None
    year: Optional[int] = None
    journal: Optional[str] = None
    doi: Optional[str] = None
    metadata_confirmed: Optional[bool] = None


class SourceCitationReq(BaseModel):
    source_id: str
    passage_id: int


def _has_pdf_magic(header: bytes) -> bool:
    head = bytes(header or b"").lstrip()[:1024].lower()
    return (head.startswith(b"%pdf-") and b"<html" not in head
            and b"<!doctype" not in head and b"captcha" not in head)


def _possible_library_match(source: dict) -> dict | None:
    """Return only exact identifier matches; never infer a paper from title text."""
    detected_pmid = (source.get("detected_pmid") or "").strip()
    doi_identifier = normalize_identifier("doi", source.get("doi"))
    doi = doi_identifier.value if doi_identifier else ""
    identifiers = {}
    if detected_pmid:
        identifiers["pmid"] = detected_pmid
    if doi:
        identifiers["doi"] = doi
    resolution = pipe.db.resolve_identity(identifiers)
    if not resolution.paper_id:
        return None
    paper = pipe.db.get(resolution.paper_id)
    if not paper:
        return None
    matched_by = {
        "pmid": "PMID",
        "doi": "DOI",
    }.get(resolution.matched_scheme, resolution.matched_scheme or "identifier")
    return {
        "paper_id": paper["pmid"],
        # Keep the legacy response key for existing Manuscript clients. Its
        # value is Evidica's stable local paper key, not necessarily a PMID.
        "pmid": paper["pmid"],
        "title": paper.get("title") or "Untitled",
        "authors": paper.get("authors") or "",
        "year": paper.get("year"),
        "doi": paper.get("doi"),
        "archived": bool(paper.get("archived_at")),
        "matched_by": matched_by.upper() if matched_by == "identifier" else matched_by,
    }


def _direct_source_payload(source: dict) -> dict:
    item = dict(source)
    document = evidence_index.document(item["source_id"]) or {}
    stored = Path(item.get("stored_path") or "")
    item.update({
        "source_kind": "direct",
        "has_pdf": bool(stored.is_file()),
        "index_status": document.get("status") or (
            "not_indexed" if stored.is_file() else "no_pdf"),
        "page_count": int(document.get("page_count") or 0),
        "passage_count": int(document.get("passage_count") or 0),
        "index_error": document.get("error"),
        "possible_library_match": None if item.get("linked_pmid")
        else _possible_library_match(item),
    })
    return item


def _linked_canonical_available(source: dict) -> bool:
    """Whether a linked source has a usable canonical Library representation."""
    pmid = source.get("linked_pmid")
    paper = pipe.db.get(pmid) if pmid else None
    if not paper:
        return False
    # Archive must not be bypassed through the preserved Direct Source.
    if paper.get("archived_at"):
        return True
    path = Path(paper.get("pdf_path") or "")
    document = evidence_index.document(pmid) or {}
    if not path.is_file() or document.get("status") not in {"ready", "needs_ocr"}:
        return False
    try:
        return bool(document.get("sha256")
                    and sha256_file(path) == document.get("sha256"))
    except OSError:
        return False


def _direct_paper_metadata(source: dict) -> dict | None:
    """Paper-shaped Direct identity, with canonical metadata when linked.

    The identity deliberately remains ``direct:<sha>`` so its citation snapshot
    always reopens the immutable Direct file, even if a Library backup later
    removes the canonical row.
    """
    paper = manuscripts.source_as_paper(source["source_id"])
    canonical = (pipe.db.get(source["linked_pmid"])
                 if source.get("linked_pmid") else None)
    if paper and canonical:
        for key in ("title", "authors", "journal", "year", "doi"):
            paper[key] = canonical.get(key)
        paper["canonical_pmid"] = canonical["pmid"]
    return paper


def _reconcile_linked_sources() -> dict:
    """Repair canonical PDF/index links after Library restore/import/startup.

    The approval to Link is durable in the Manuscript database. A Library
    backup may predate that link, so restoring it can bring the paper back
    without its PDF fields or derived index. Reattach the immutable Direct PDF
    and rebuild only the missing canonical representation.
    """
    repaired = 0
    errors = []
    for source in manuscripts.list_sources(scope="all", include_linked=True):
        pmid = source.get("linked_pmid")
        paper = pipe.db.get(pmid) if pmid else None
        if not paper:
            continue
        direct_path = Path(source.get("stored_path") or "")
        current_path = Path(paper.get("pdf_path") or "")
        # Preserve a valid PDF restored with the Library. If none is present,
        # reattach the immutable Direct bytes approved by the original Link.
        path = current_path if current_path.is_file() else direct_path
        if not path.is_file():
            errors.append({"source_id": source["source_id"], "error": "PDF file missing"})
            continue
        if _linked_canonical_available(source):
            continue
        if not current_path.is_file():
            pipe.db.update(pmid, pdf_status=PdfStatus.DOWNLOADED.value,
                           pdf_path=str(path), pdf_source="direct-link")
        try:
            index_pdf(evidence_index, pmid, path,
                      source.get("filename") or path.name)
            repaired += 1
        except Exception as exc:
            errors.append({"source_id": source["source_id"], "error": str(exc)})
    return {"repaired": repaired, "errors": errors}


# Also covers a database restored or replaced outside the running UI.
_reconcile_linked_sources()


# ---- page -------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def index():
    return (HERE / "index.html").read_text(encoding="utf-8").replace(
        "{{version}}", __version__)


# ---- reads ------------------------------------------------------------
@app.get("/api/stats")
def stats():
    return pipe.stats()


@app.get("/api/settings")
def get_settings():
    return settings_public()


@app.post("/api/settings")
def post_settings(req: SettingsReq):
    updates = {k: v for k, v in req.model_dump(exclude_unset=True).items()
               if v is not None}
    settings_save(updates)
    return settings_public()


@app.get("/api/vault-info")
def vault_info(path: str = ""):
    """Live-validate a vault path the user typed or picked (exists + md count)."""
    return _vault_info(path)


@app.post("/api/pick-folder")
def pick_folder():
    """Open the native folder picker so the user can select the vault folder
    rather than typing its path. Returns the chosen folder's info, {cancelled},
    or {error}, so the UI can fall back to manual entry instead of a 500."""
    try:
        chosen = _choose_folder()
    except Exception as exc:
        return {"error": f"Couldn't open a folder picker ({exc}). "
                         "Paste the vault path instead."}
    if not chosen:
        return {"cancelled": True}
    return _vault_info(chosen)


def _clear_library_unlocked():
    db_path = Path(pipe.db.path)
    backup_path = _backup_db()          # complete backup (WAL folded in) before wiping
    if backup_path:
        _remove_db_files(db_path)
    pipe.db.init()
    # Library passages are derived and can be rebuilt. Direct Manuscript sources
    # live outside the Library and deliberately survive a Library reset.
    evidence_index.clear_library()
    # search streams live in settings, not the DB, so clear them too for a true
    # reset, but keep the rest of the setup (email, key, vault, name, note).
    settings_save({"search_streams": []})
    # forget the sync snapshot so a later sync re-imports notes from scratch
    # instead of treating the now-empty DB as "nothing changed".
    reset_sync_state()
    return {"ok": True, "backup_path": str(backup_path) if backup_path else None}


@app.post("/api/library/clear")
def clear_library():
    try:
        with pipe.search.library_maintenance():
            return _clear_library_unlocked()
    except SearchMaintenanceConflict as exc:
        return JSONResponse({"error": str(exc), "code": exc.code},
                            status_code=409)


@app.get("/api/library/backups")
def list_backups():
    db_path = Path(pipe.db.path)
    backup_dir = db_path.parent / "backups"
    if not backup_dir.exists():
        return {"backups": []}
    backups = []
    visible = [p for p in backup_dir.glob("evidica_*.db")
               if not p.name.startswith("evidica_before_restore_")]
    for path in sorted(visible, key=lambda p: p.stat().st_mtime, reverse=True):
        stat = path.stat()
        backups.append({
            "name": path.name,
            "path": str(path),
            "size": stat.st_size,
            "modified": stat.st_mtime,
        })
    return {"backups": backups}


def _restore_library_unlocked(req: RestoreReq):
    db_path = Path(pipe.db.path)
    backup_dir = db_path.parent / "backups"
    selected = (backup_dir / req.backup).resolve()
    if selected.parent != backup_dir.resolve() or selected.suffix != ".db":
        return JSONResponse({"error": "invalid backup"}, status_code=400)
    if not selected.exists():
        return JSONResponse({"error": "backup not found"}, status_code=404)
    # Validate and migrate a throwaway copy first. A corrupt backup must never
    # replace the working Library merely because Restore was clicked.
    candidate_path = db_path.parent / f".evidica_restore_{uuid.uuid4().hex}.db"
    previous_backup = None
    try:
        uri = selected.resolve().as_uri() + "?mode=ro"
        # closing(): the connection's own "with" ends a transaction and leaves
        # the file open, and Windows cannot delete or replace an open file.
        with closing(sqlite3.connect(uri, uri=True)) as check:
            integrity = check.execute("PRAGMA integrity_check(1)").fetchone()
            has_papers = check.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='papers'"
            ).fetchone()
        if not integrity or integrity[0] != "ok" or not has_papers:
            return JSONResponse({"error": "backup is not a valid Evidica Library"},
                                status_code=422)
        shutil.copy2(selected, candidate_path)
        candidate = pipe.db.__class__(path=str(candidate_path))
        candidate.init()
        with candidate.conn() as c:
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")

        # Keep a hidden rollback point for the current Library, then atomically
        # replace only the main DB file after removing stale WAL/SHM sidecars.
        previous_backup = _backup_db(prefix="evidica_before_restore")
        for suffix in ("-wal", "-shm"):
            Path(str(db_path) + suffix).unlink(missing_ok=True)
        os.replace(candidate_path, db_path)
        pipe.db.init()
    except Exception as exc:
        if previous_backup and previous_backup.exists():
            try:
                _remove_db_files(db_path)
                shutil.copy2(previous_backup, db_path)
                pipe.db.init()
            except Exception:
                pass
        return JSONResponse({"error": f"Could not restore this backup: {exc}"},
                            status_code=422)
    finally:
        for suffix in ("", "-wal", "-shm"):
            Path(str(candidate_path) + suffix).unlink(missing_ok=True)
    # Never serve passages from the library that was active before this restore;
    # direct Manuscript sources are independent and stay indexed.
    evidence_index.clear_library()
    linked = _reconcile_linked_sources()
    return {"ok": True, "restored_from": str(selected),
            "previous_backup": str(previous_backup) if previous_backup else None,
            "linked_sources": linked}


@app.post("/api/library/restore")
def restore_library(req: RestoreReq):
    try:
        with pipe.search.library_maintenance():
            return _restore_library_unlocked(req)
    except SearchMaintenanceConflict as exc:
        return JSONResponse({"error": str(exc), "code": exc.code},
                            status_code=409)


@app.get("/api/papers")
def papers(stream: str = None, triage: str = None,
           pdf_status: str = None, search: str = None, source: str = None,
           scope: str = "active"):
    try:
        rows = pipe.db.list(stream=stream, triage=triage, scope=scope,
                            pdf_status=pdf_status, search=search,
                            limit=LIBRARY_LIMIT, enrich=True)
        return ([row for row in rows if source in row.get("sources", [])]
                if source else rows)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@app.post("/api/library/archive")
def archive_library(req: LibraryArchiveReq):
    pmids = list(dict.fromkeys(p.strip() for p in req.pmids if p and p.strip()))
    if not pmids:
        return JSONResponse({"error": "Select at least one Library paper."},
                            status_code=400)
    changed = pipe.db.set_archived(pmids, req.archived)
    return {"ok": True, "archived": req.archived, "changed": changed,
            "pmids": pmids, "stats": pipe.db.stats()}


# ---- manuscript + exact-source evidence -------------------------------
@app.get("/api/manuscript")
def get_manuscript():
    return manuscripts.get()


@app.put("/api/manuscript")
def save_manuscript(req: ManuscriptReq):
    try:
        return manuscripts.save(title=req.title, body=req.body,
                                citation_style=req.citation_style,
                                expected_revision=req.revision)
    except RevisionConflict as exc:
        return JSONResponse({"error": "revision_conflict", "current": exc.current},
                            status_code=409)


def _evidence_actor() -> tuple[str, str]:
    values = settings_effective()
    name = (values.get("evidence_actor_name") or values.get("builder_name")
            or "Local user")
    role = values.get("evidence_actor_role") or "Author"
    if role not in ACTOR_ROLES:
        role = "Author"
    return str(name), str(role)


def _current_document_hashes() -> dict[str, str]:
    """Verify bytes for sources already frozen into an Evidence Chain.

    The evidence index is derived and may still hold an older SHA after a file
    is externally replaced. Hash only chain-referenced files, with a stat-keyed
    cache, so UI reads detect real source drift without scanning the Library.
    """
    with manuscripts.conn() as c:
        source_ids = [row[0] for row in c.execute(
            "SELECT DISTINCT source_id FROM evidence_snapshots").fetchall()]
    documents = evidence_index.documents()
    verified: dict[str, str] = {}
    for source_id in source_ids:
        document = documents.get(source_id) or {}
        path = Path(document.get("stored_path") or "")
        try:
            stat = path.stat()
            cached = EVIDENCE_FILE_HASH_CACHE.get(str(path))
            key = (int(stat.st_mtime_ns), int(stat.st_size))
            if cached and cached[:2] == key:
                digest = cached[2]
            else:
                digest = sha256_file(path)
                EVIDENCE_FILE_HASH_CACHE[str(path)] = (*key, digest)
        except OSError:
            continue
        verified[source_id] = digest
    return verified


def _evidence_papers() -> dict[str, dict]:
    _reconcile_linked_sources()
    papers = {row["pmid"]: row for row in pipe.db.list(scope="active", limit=100000)}
    for source in manuscripts.list_sources(scope="active", include_linked=True):
        if _linked_canonical_available(source):
            continue
        paper = _direct_paper_metadata(source)
        if paper:
            papers[source["source_id"]] = paper
    return papers


def _evidence_search(query: str, limit: int) -> list[dict]:
    papers = _evidence_papers()
    results = evidence_index.search(query, papers, limit=min(max(limit, 1), 20))
    from ..stages.cite import cite as _cite
    for item in results:
        paper = papers[item.get("source_id") or item.get("pmid")]
        item["citation"] = _cite(paper, "apa")
    return results


@app.exception_handler(RevisionConflict)
def _revision_conflict(request, exc):
    return JSONResponse({"error": "revision_conflict",
                         "current": manuscripts.get()}, status_code=409)


@app.exception_handler(EvidenceChainError)
def _chain_error(request, exc):
    status = (404 if isinstance(exc, EvidenceChainNotFound)
              else 409 if isinstance(exc, EvidenceChainConflict) else 400)
    return JSONResponse({"error": str(exc), "code": exc.code}, status_code=status)


@app.get("/api/manuscript/evidence-groups")
def list_evidence_groups(include_archived: bool = False):
    hashes = _current_document_hashes()
    return {
        "groups": evidence_chain.list_groups(
            include_archived=include_archived, current_hashes=hashes),
        "unassigned_evidence": evidence_chain.legacy_unassigned(),
        "audit": evidence_chain.verify_audit(),
        "roles": list(EVIDENCE_ROLES),
        "actor_roles": list(ACTOR_ROLES),
    }


@app.post("/api/manuscript/evidence-groups")
def create_evidence_group(req: EvidenceGroupCreateReq):
    actor_name, actor_role = _evidence_actor()
    group = evidence_chain.create_group(
        start=req.start, end=req.end, expected_revision=req.revision,
        label=req.label, actor_name=actor_name, actor_role=actor_role)
    return {"group": group, "manuscript": manuscripts.get()}


@app.get("/api/manuscript/evidence-groups/{group_id}")
def get_evidence_group(group_id: str):
    return {"group": evidence_chain.get_group(
        group_id, current_hashes=_current_document_hashes())}


@app.patch("/api/manuscript/evidence-groups/{group_id}")
def patch_evidence_group(group_id: str, req: EvidenceGroupPatchReq):
    actor_name, actor_role = _evidence_actor()
    evidence_chain.update_group(
        group_id, expected_revision=req.revision, label=req.label,
        archived=req.archived, actor_name=actor_name, actor_role=actor_role)
    return {"group": evidence_chain.get_group(
                group_id, current_hashes=_current_document_hashes()),
            "manuscript": manuscripts.get()}


@app.post("/api/manuscript/evidence-groups/{group_id}/reanchor")
def reanchor_evidence_group(group_id: str, req: EvidenceGroupReanchorReq):
    actor_name, actor_role = _evidence_actor()
    evidence_chain.reanchor(
        group_id, start=req.start, end=req.end,
        expected_revision=req.revision, actor_name=actor_name,
        actor_role=actor_role)
    return {"group": evidence_chain.get_group(
                group_id, current_hashes=_current_document_hashes()),
            "manuscript": manuscripts.get()}


@app.post("/api/manuscript/evidence-groups/{group_id}/search")
def search_evidence_group(group_id: str, req: EvidenceGroupSearchReq):
    actor_name, actor_role = _evidence_actor()
    group = evidence_chain.get_group(group_id)
    query = (req.query or (group.get("claim") or {}).get("claim_text") or "").strip()
    results = _evidence_search(query, req.limit)
    run = evidence_chain.record_search(
        group_id, query=query, results=results, result_limit=req.limit,
        expected_revision=req.revision, actor_name=actor_name,
        actor_role=actor_role)
    return run


@app.post("/api/manuscript/evidence-groups/{group_id}/evidence")
def attach_group_evidence(group_id: str, req: EvidenceGroupAttachReq):
    actor_name, actor_role = _evidence_actor()
    passage = evidence_index.passage(req.passage_id)
    if not passage or str(passage.get("source_id") or passage.get("pmid") or "") != req.source_id:
        return JSONResponse({"error": "Evidence passage not found."}, status_code=404)
    document = evidence_index.document(req.source_id) or {}
    passage["document_sha256"] = document.get("sha256") or ""
    papers = _evidence_papers()
    paper = papers.get(req.source_id)
    if not paper:
        return JSONResponse({"error": "Evidence source is no longer active."}, status_code=404)
    if req.source_id.startswith("direct:"):
        source = manuscripts.get_source(req.source_id)
        canonical = (pipe.db.get(source.get("linked_pmid"))
                     if source and source.get("linked_pmid") else None)
        if not source or source.get("archived_at"):
            return JSONResponse({"error": "Direct source is not active."}, status_code=404)
        if not source.get("metadata_confirmed") and not canonical:
            return JSONResponse(
                {"error": "Confirm title and authors before attaching this evidence.",
                 "code": "metadata_required",
                 "source": _direct_source_payload(source)}, status_code=409)
        identifiers = [
            {"scheme": scheme, "value": value, "provider": "direct"}
            for scheme, value in (("doi", paper.get("doi")),
                                  ("pmid", paper.get("canonical_pmid"))) if value]
        provenance = [{"origin": "direct_pdf", "source_id": req.source_id,
                       "document_sha256": passage["document_sha256"]}]
    else:
        identifiers = pipe.db.identifiers_for(req.source_id)
        provenance = pipe.db.discovery_provenance_for(req.source_id)
        if not provenance:
            provenance = [{"origin": "library_without_search_run",
                           "source_id": req.source_id}]
    evidence_chain.add_evidence(
        group_id, search_run_id=req.search_run_id, passage=passage,
        paper=paper, identifiers=identifiers, provenance=provenance,
        evidence_role=req.evidence_role, note=req.note,
        expected_revision=req.revision, actor_name=actor_name,
        actor_role=actor_role)
    return {"group": evidence_chain.get_group(
                group_id, current_hashes=_current_document_hashes()),
            "manuscript": manuscripts.get()}


@app.patch("/api/manuscript/evidence-groups/{group_id}/evidence/{link_id}")
def patch_group_evidence(group_id: str, link_id: str, req: EvidenceLinkPatchReq):
    actor_name, actor_role = _evidence_actor()
    evidence_chain.update_evidence(
        group_id, link_id, expected_revision=req.revision,
        evidence_role=req.evidence_role, note=req.note,
        actor_name=actor_name, actor_role=actor_role)
    return {"group": evidence_chain.get_group(
                group_id, current_hashes=_current_document_hashes()),
            "manuscript": manuscripts.get()}


@app.delete("/api/manuscript/evidence-groups/{group_id}/evidence/{link_id}")
def delete_group_evidence(group_id: str, link_id: str,
                          req: EvidenceGroupRevisionReq):
    actor_name, actor_role = _evidence_actor()
    evidence_chain.remove_evidence(
        group_id, link_id, expected_revision=req.revision,
        actor_name=actor_name, actor_role=actor_role)
    return {"group": evidence_chain.get_group(
                group_id, current_hashes=_current_document_hashes()),
            "manuscript": manuscripts.get()}


@app.post("/api/manuscript/evidence-groups/{group_id}/citation/repair")
def repair_group_citation(group_id: str, req: CitationRepairReq):
    actor_name, actor_role = _evidence_actor()
    evidence_chain.repair_citation(
        group_id, start=req.start, end=req.end,
        expected_revision=req.revision, actor_name=actor_name,
        actor_role=actor_role)
    return {"group": evidence_chain.get_group(
                group_id, current_hashes=_current_document_hashes()),
            "manuscript": manuscripts.get()}


@app.post("/api/manuscript/evidence-groups/{group_id}/review")
def review_evidence_group(group_id: str, req: EvidenceGroupRevisionReq):
    actor_name, actor_role = _evidence_actor()
    group = evidence_chain.review(
        group_id, expected_revision=req.revision,
        current_hashes=_current_document_hashes(),
        actor_name=actor_name, actor_role=actor_role)
    return {"group": group, "manuscript": manuscripts.get()}


@app.get("/api/manuscript/evidence-chain/verify")
def verify_evidence_chain():
    audit = evidence_chain.verify_audit()
    groups = evidence_chain.list_groups(current_hashes=_current_document_hashes())
    audit["incomplete_groups"] = [group["id"] for group in groups
                                  if group["effective_status"] != "reviewed"]
    audit["verification_status"] = (
        "complete" if audit["valid"] and groups and not audit["incomplete_groups"]
        else "incomplete")
    return audit


@app.get("/api/manuscript/evidence-chain/export")
def export_evidence_chain(format: str = "zip"):
    data = evidence_chain.export_data(current_hashes=_current_document_hashes())
    if format == "json":
        return data
    if format == "markdown":
        return Response(evidence_chain_markdown(data), media_type="text/markdown",
                        headers={"Content-Disposition":
                                 'attachment; filename="evidence-chain.md"'})
    if format == "pdf":
        return Response(evidence_chain_pdf(data, KR_FONT),
                        media_type="application/pdf",
                        headers={"Content-Disposition":
                                 'attachment; filename="evidence-chain.pdf"'})
    if format != "zip":
        return JSONResponse({"error": "format must be zip, json, markdown, or pdf"},
                            status_code=400)
    return Response(evidence_chain_zip(data, KR_FONT),
                    media_type="application/zip",
                    headers={"Content-Disposition":
                             'attachment; filename="evidica-evidence-chain.zip"'})


@app.post("/api/manuscript/evidence-chain/export")
def save_evidence_chain():
    """Export audit (ZIP) through the OS Save dialog, which opens in
    evidica_work/evidence_chain/ with a dated default name. The GET above is
    the browser download; the native window (pywebview) ignores link
    downloads, so the UI posts here, the same way the Library export works."""
    folder = WORK_DIR / "evidence_chain"
    default = "evidence-chain_" + datetime.now().strftime("%Y%m%d_%H%M") + ".zip"
    try:
        chosen = _choose_save_path(default, folder)
    except Exception as exc:
        return JSONResponse({"error": f"Couldn't open a save dialog ({exc})."},
                            status_code=500)
    if not chosen:
        return {"cancelled": True}
    path = Path(chosen)
    if path.suffix.lower() != ".zip":
        path = path.with_suffix(".zip")
    data = evidence_chain.export_data(current_hashes=_current_document_hashes())
    try:
        path.write_bytes(evidence_chain_zip(data, KR_FONT))
    except OSError as exc:
        return JSONResponse({"error": f"Couldn't write {path}: {exc}"}, status_code=500)
    return {"path": str(path), "groups": len(data["groups"])}


@app.get("/api/manuscript/sources")
def manuscript_sources(search: str = "", limit: int = 200,
                       kind: str = "library", scope: str = "active"):
    limit = min(max(limit, 1), 500)
    if scope not in {"active", "archived", "all"}:
        return JSONResponse({"error": "scope must be active, archived, or all"},
                            status_code=400)
    if kind == "direct":
        rows = manuscripts.list_sources(scope=scope, search=search or None,
                                        include_linked=True)[:limit]
        all_rows = manuscripts.list_sources(scope="all", include_linked=True)
        return {
            "sources": [_direct_source_payload(row) for row in rows],
            "counts": {
                "active": sum(1 for row in all_rows if not row.get("archived_at")),
                "archived": sum(1 for row in all_rows if row.get("archived_at")),
                "all": len(all_rows),
            },
            "pdf_support": support_available(),
        }
    if kind != "library":
        return JSONResponse({"error": "kind must be library or direct"},
                            status_code=400)
    rows = pipe.db.list(search=search or None, scope=scope, limit=limit)
    indexed = evidence_index.documents()
    out = []
    for row in rows:
        doc = indexed.get(row["pmid"]) or {}
        pdf_path = Path(row["pdf_path"]) if row.get("pdf_path") else None
        item = {k: row.get(k) for k in
                ("pmid", "title", "authors", "journal", "year", "doi",
                 "pdf_status", "pdf_source", "archived_at")}
        item.update({
            "source_id": row["pmid"], "source_kind": "library",
            "has_pdf": bool(pdf_path and pdf_path.is_file()),
            "index_status": doc.get("status") or (
                "not_indexed" if pdf_path and pdf_path.is_file() else "no_pdf"),
            "page_count": int(doc.get("page_count") or 0),
            "passage_count": int(doc.get("passage_count") or 0),
            "original_name": doc.get("original_name") or "",
            "index_error": doc.get("error"),
        })
        out.append(item)
    return {"sources": out, "pdf_support": support_available()}


@app.post("/api/manuscript/sources/direct")
async def upload_direct_source(request: Request):
    """Store an immutable, content-addressed PDF outside the Library."""
    direct_dir = PDF_DIR / "direct"
    direct_dir.mkdir(parents=True, exist_ok=True)
    original_name = Path(unquote(
        request.headers.get("x-evidica-filename") or "uploaded-paper.pdf"
    )).name[:240]
    temp = direct_dir / f".{uuid.uuid4().hex}.uploading"
    digest = hashlib.sha256()
    header = bytearray()
    size = 0
    try:
        with temp.open("wb") as handle:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_PDF_BYTES:
                    raise OverflowError
                digest.update(chunk)
                if len(header) < 4096:
                    header.extend(chunk[:4096 - len(header)])
                handle.write(chunk)
        if size < 8 or not _has_pdf_magic(bytes(header)):
            temp.unlink(missing_ok=True)
            return JSONResponse({"error": "That file is not a valid PDF."},
                                status_code=400)
        sha256 = digest.hexdigest()
        dest = direct_dir / f"{sha256}.pdf"
        already_stored = dest.exists()
        storage_repaired = False
        if already_stored:
            try:
                stored_hash = sha256_file(dest)
            except OSError:
                stored_hash = ""
            if stored_hash == sha256:
                temp.unlink(missing_ok=True)
            else:
                # The filename is a content-address contract. If external/iCloud
                # corruption broke it, the freshly verified upload repairs the
                # immutable object atomically instead of trusting dest.exists().
                os.replace(temp, dest)
                storage_repaired = True
        else:
            os.replace(temp, dest)
    except OverflowError:
        temp.unlink(missing_ok=True)
        return JSONResponse(
            {"error": "PDF is larger than the 100 MB local upload limit."},
            status_code=413)
    except OSError as exc:
        temp.unlink(missing_ok=True)
        return JSONResponse({"error": f"Could not save the PDF: {exc}"},
                            status_code=500)
    except Exception as exc:
        return JSONResponse({"error": f"PDF upload was interrupted: {exc}"},
                            status_code=400)
    finally:
        # Harmless after os.replace(); essential when the client disconnects
        # between chunks or another unexpected streaming error occurs.
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass

    try:
        suggestions = await run_in_threadpool(extract_pdf_metadata, dest)
    except Exception:
        # Metadata is only an unconfirmed convenience suggestion. A readable
        # evidence index is attempted independently below.
        suggestions = {}
    source, created = manuscripts.register_source(
        sha256=sha256, filename=original_name, stored_path=str(dest),
        suggestions=suggestions)
    document = evidence_index.document(source["source_id"])
    if (storage_repaired or not document
            or document.get("status") not in {"ready", "needs_ocr"}):
        try:
            document = await run_in_threadpool(
                index_pdf, evidence_index, source["source_id"], dest, original_name)
        except Exception as exc:
            document = evidence_index.document(source["source_id"]) or {
                "status": "failed", "error": str(exc)}
    source = manuscripts.get_source(source["source_id"]) or source
    payload = _direct_source_payload(source)
    return {"ok": True, "source": payload,
            "deduplicated": bool(already_stored or not created),
            "storage_repaired": storage_repaired,
            "index_status": document.get("status"),
            "error": document.get("error")}


@app.patch("/api/manuscript/sources/{source_id}")
def patch_direct_source(source_id: str, req: DirectSourcePatchReq):
    source = manuscripts.get_source(source_id)
    if not source:
        return JSONResponse({"error": "Direct source not found."}, status_code=404)
    changes = req.model_dump(exclude_unset=True)
    for key in ("title", "authors", "journal", "doi"):
        if key in changes and changes[key] is not None:
            changes[key] = changes[key].strip()
    year = changes.get("year")
    if year is not None and not (1000 <= int(year) <= datetime.now().year + 1):
        return JSONResponse({"error": "Enter a valid publication year or leave it blank."},
                            status_code=422)
    if changes.get("metadata_confirmed"):
        title = changes.get("title", source.get("title")) or ""
        authors = changes.get("authors", source.get("authors")) or ""
        if not title.strip() or not authors.strip():
            return JSONResponse(
                {"error": "Title and authors are required before citing this PDF.",
                 "code": "metadata_required", "source": _direct_source_payload(source)},
                status_code=422)
    try:
        updated = manuscripts.update_source(source_id, **changes)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    return {"ok": True, "source": _direct_source_payload(updated)}


@app.post("/api/manuscript/sources/archive")
def archive_direct_sources(req: DirectArchiveReq):
    source_ids = list(dict.fromkeys(
        source_id.strip() for source_id in req.source_ids
        if source_id and source_id.strip()))
    if not source_ids:
        return JSONResponse({"error": "Select at least one Direct PDF source."},
                            status_code=400)
    try:
        rows = manuscripts.archive_sources(source_ids, req.archived)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"ok": True, "archived": req.archived,
            "changed": len(rows),
            "sources": [_direct_source_payload(row) for row in rows]}


@app.post("/api/manuscript/sources/{source_id}/link")
async def link_direct_source(source_id: str):
    source = manuscripts.get_source(source_id)
    if not source:
        return JSONResponse({"error": "Direct source not found."}, status_code=404)
    if source.get("archived_at"):
        return JSONResponse({"error": "Restore this Direct Source before linking it."},
                            status_code=409)
    match = _possible_library_match(source)
    if not match:
        return JSONResponse(
            {"error": "No exact PMID or DOI Library match is available."},
            status_code=409)
    paper = pipe.db.get(match["pmid"])
    path = Path(source.get("stored_path") or "")
    if not paper or not path.is_file():
        return JSONResponse({"error": "The matched paper or PDF is unavailable."},
                            status_code=404)
    existing_path = Path(paper.get("pdf_path") or "")
    if existing_path.is_file():
        try:
            existing_hash = sha256_file(existing_path)
        except OSError as exc:
            return JSONResponse(
                {"error": f"The existing Library PDF could not be verified: {exc}",
                 "code": "library_pdf_unverifiable", "paper": paper},
                status_code=409)
        if existing_hash != source.get("sha256"):
            return JSONResponse(
                {"error": "This Library paper already has a different PDF. "
                          "It was not replaced, so existing citation page traces stay valid.",
                 "code": "library_pdf_conflict", "paper": paper,
                 "source": _direct_source_payload(source)},
                status_code=409)
    previous = {key: paper.get(key) for key in
                ("pdf_status", "pdf_path", "pdf_source")}
    pipe.db.update(paper["pmid"], pdf_status=PdfStatus.DOWNLOADED.value,
                   pdf_path=str(path), pdf_source="direct-link")
    try:
        document = await run_in_threadpool(index_pdf, evidence_index, paper["pmid"],
                                           path, source.get("filename") or path.name)
    except Exception as exc:
        # Link becomes canonical only after that representation is indexable.
        # Restore the prior paper fields and, if necessary, its prior index.
        pipe.db.update(paper["pmid"], **previous)
        old_path = Path(previous.get("pdf_path") or "")
        if old_path.is_file():
            try:
                await run_in_threadpool(index_pdf, evidence_index, paper["pmid"],
                                        old_path, old_path.name)
            except Exception:
                pass
        return JSONResponse(
            {"error": f"Could not finish the Library link: {exc}",
             "code": "link_index_failed", "source": _direct_source_payload(source)},
            status_code=422)
    linked = manuscripts.link_source(source_id, paper["pmid"])
    return {"ok": True, "source": _direct_source_payload(linked),
            "paper": pipe.db.get(paper["pmid"]),
            "index_status": document.get("status"), "index_error": None}


@app.get("/api/manuscript/references")
def manuscript_references():
    return {"references": manuscripts.references()}


@app.post("/api/manuscript/evidence")
def find_evidence(req: EvidenceReq):
    text = (req.text or "").strip()
    if len(text) < 12:
        return JSONResponse(
            {"error": "Select or write a complete sentence before finding evidence."},
            status_code=400)
    results = _evidence_search(text, req.limit)
    return {"query": text, "count": len(results), "results": results,
            "method": "BM25 passage retrieval + metadata tie-break"}


@app.post("/api/manuscript/citations/{pmid}")
def insert_manuscript_citation(pmid: str, req: ManuscriptCitationReq):
    return _insert_manuscript_citation(pmid, req.passage_id)


@app.post("/api/manuscript/citations")
def insert_source_citation(req: SourceCitationReq):
    return _insert_manuscript_citation(req.source_id, req.passage_id)


def _insert_manuscript_citation(source_id: str, passage_id: int):
    if source_id.startswith("direct:"):
        source = manuscripts.get_source(source_id)
        if not source or source.get("archived_at"):
            return JSONResponse({"error": "Source is not active."}, status_code=404)
        canonical = (pipe.db.get(source["linked_pmid"])
                     if source.get("linked_pmid") else None)
        if canonical and canonical.get("archived_at"):
            return JSONResponse({"error": "The linked Library paper is Archived."},
                                status_code=404)
        if canonical and _linked_canonical_available(source):
            return JSONResponse(
                {"error": "This PDF is linked to its canonical Library paper.",
                 "code": "linked_source", "source_id": source["linked_pmid"]},
                status_code=409)
        if canonical:
            # A restore/import may have brought canonical metadata back before
            # its derived index could be rebuilt. Preserve that metadata while
            # allowing the still-auditable Direct passage to be cited.
            paper = _direct_paper_metadata(source)
        elif not source.get("metadata_confirmed"):
            return JSONResponse(
                {"error": "Confirm title and authors before inserting this citation.",
                 "code": "metadata_required",
                 "source": _direct_source_payload(source)},
                status_code=409)
        else:
            paper = _direct_paper_metadata(source)
    else:
        paper = pipe.db.get(source_id)
        if paper and paper.get("archived_at"):
            paper = None
    if not paper:
        return JSONResponse({"error": "Source is no longer available for citation."},
                            status_code=404)
    passage = evidence_index.passage(passage_id)
    if not passage or (passage.get("source_id") or passage.get("pmid")) != source_id:
        return JSONResponse({"error": "Evidence passage not found."}, status_code=404)
    document = evidence_index.document(source_id) or {}
    evidence = {
        "id": passage["id"], "text": passage["text_original"],
        "page": passage["page"], "section": passage.get("section") or "",
        "boxes": passage.get("boxes") or [],
        "document_sha256": document.get("sha256") or "",
    }
    return manuscripts.register_reference(paper, evidence)


@app.delete("/api/manuscript/citations/{pmid}")
def remove_manuscript_citation(pmid: str):
    return {"ok": manuscripts.remove_reference(pmid),
            "references": manuscripts.references()}


# ---- statistics methods (read-only reference; context §5) -------------
# Detection is computed on read from title + abstract: no DB writes, no schema
# change, no network. Kept off /api/papers so Library/Citation stay untouched.
@app.get("/api/stats-methods")
def stats_methods():
    """The whole curated knowledge base (all reference cards, KB order)."""
    return {"methods": stats_kb.all_cards()}


@app.get("/api/papers/{pmid}/stats-methods")
def paper_stats_methods(pmid: str):
    """Statistics methods detected in one paper's title + abstract, fetched
    lazily when the Library abstract is expanded, so table loads stay free of
    the full-library detection cost (~0.6 s for a few hundred papers)."""
    row = pipe.db.get(pmid)
    if not row:
        return JSONResponse({"error": "unknown paper_id"}, status_code=404)
    names = {m["id"]: m["name"] for m in stats_kb.all_cards()}
    ids = stats_kb.detect(row.get("title") or "", row.get("abstract") or "")
    return {"pmid": pmid, "stats_methods": [{"id": i, "name": names[i]} for i in ids]}


@app.get("/api/stats-methods/{method_id}")
def stats_method(method_id: str):
    card = stats_kb.card(method_id)
    if not card:
        return JSONResponse({"error": "unknown method"}, status_code=404)
    return card


@app.get("/api/pdf/{pmid}")
def get_pdf(pmid: str):
    row = pipe.db.get(pmid)
    if row and row.get("pdf_path") and Path(row["pdf_path"]).exists():
        return FileResponse(row["pdf_path"], media_type="application/pdf")
    return JSONResponse({"error": "no pdf on file"}, status_code=404)


@app.get("/api/manuscript/sources/{source_id}/pdf")
def get_direct_pdf(source_id: str):
    # Known-ID access remains available after Archive so an already inserted
    # citation can always reopen its immutable source PDF.
    source = manuscripts.get_source(source_id)
    path = Path(source.get("stored_path") or "") if source else None
    if path and path.is_file():
        return FileResponse(path, media_type="application/pdf",
                            filename=source.get("filename") or path.name,
                            content_disposition_type="inline")
    return JSONResponse({"error": "Direct source PDF is unavailable."},
                        status_code=404)


@app.get("/api/manuscript/sources/{source_id}/page/{page_number}.png")
def get_direct_pdf_page(source_id: str, page_number: int):
    source = manuscripts.get_source(source_id)
    path = Path(source.get("stored_path") or "") if source else None
    if not path or not path.is_file():
        return JSONResponse({"error": "Direct source PDF is unavailable."},
                            status_code=404)
    try:
        content = render_pdf_page(path, page_number)
    except PdfSupportError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    return Response(content=content, media_type="image/png",
                    headers={"Content-Disposition":
                             f'inline; filename="direct-p{page_number}.png"'})


@app.post("/api/papers/{pmid}/pdf")
async def attach_manual_pdf(pmid: str, request: Request):
    """Attach a user-retrieved PDF to an existing library record, then index it.

    The request body is the PDF itself (not multipart), which avoids another
    upload dependency and works in both the browser and pywebview wrapper.
    """
    paper = pipe.db.get(pmid)
    if not paper or paper.get("archived_at"):
        return JSONResponse({"error": "Choose a paper already in the Library."},
                            status_code=404)
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(pmid.encode("utf-8", errors="replace")).hexdigest()[:20]
    dest = PDF_DIR / f"manual_{key}.pdf"
    temp = PDF_DIR / f".{dest.name}.{uuid.uuid4().hex}.uploading"
    original_name = Path(unquote(request.headers.get("x-evidica-filename") or "paper.pdf")).name[:240]
    try:
        size = 0
        header = bytearray()
        with temp.open("wb") as handle:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_PDF_BYTES:
                    raise OverflowError
                if len(header) < 4096:
                    header.extend(chunk[:4096 - len(header)])
                handle.write(chunk)
        if size < 2048 or not looks_like_pdf(bytes(header)):
            temp.unlink(missing_ok=True)
            return JSONResponse({"error": "That file is not a valid PDF."}, status_code=400)
        os.replace(temp, dest)
    except OverflowError:
        temp.unlink(missing_ok=True)
        return JSONResponse({"error": "PDF is larger than the 100 MB local upload limit."},
                            status_code=413)
    except OSError as exc:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        return JSONResponse({"error": f"Could not save the PDF: {exc}"}, status_code=500)

    pipe.db.update(pmid, pdf_status=PdfStatus.DOWNLOADED.value,
                   pdf_path=str(dest), pdf_source="manual")
    try:
        document = await run_in_threadpool(index_pdf, evidence_index, pmid,
                                           dest, original_name)
    except Exception as exc:
        return {"ok": True, "pmid": pmid, "pdf_status": "downloaded",
                "index_status": "failed", "error": str(exc)}
    return {"ok": True, "pmid": pmid, "pdf_status": "downloaded",
            "index_status": document["status"], "page_count": document["page_count"],
            "passage_count": document["passage_count"], "error": document.get("error")}


@app.post("/api/papers/{pmid}/index")
async def index_existing_pdf(pmid: str):
    row = pipe.db.get(pmid)
    if not row or row.get("archived_at"):
        return JSONResponse({"error": "Paper is not in the Library."}, status_code=404)
    path = Path(row["pdf_path"]) if row.get("pdf_path") else None
    if not path or not path.is_file():
        return JSONResponse({"error": "Attach or download the PDF first."}, status_code=404)
    prior = evidence_index.document(pmid) or {}
    try:
        document = await run_in_threadpool(index_pdf, evidence_index, pmid, path,
                                           prior.get("original_name") or path.name)
    except Exception as exc:
        return JSONResponse({"error": str(exc), "index_status": "failed"},
                            status_code=422)
    return {"ok": True, **document}


@app.get("/api/pdf/{pmid}/page/{page_number}.png")
def get_pdf_page(pmid: str, page_number: int):
    row = pipe.db.get(pmid)
    path = Path(row["pdf_path"]) if row and row.get("pdf_path") else None
    if not path or not path.is_file():
        return JSONResponse({"error": "PDF is not available."}, status_code=404)
    try:
        content = render_pdf_page(path, page_number)
    except PdfSupportError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    return Response(content=content, media_type="image/png",
                    headers={"Content-Disposition": f'inline; filename="{pmid}-p{page_number}.png"'})


@app.get("/api/citation/{pmid}")
def get_citation(pmid: str, style: str = "apa"):
    from ..stages.cite import cite as _cite, STYLES
    row = pipe.db.get(pmid)
    if not row or row.get("archived_at"):
        return JSONResponse({"error": "not in library"}, status_code=404)
    style = style if style in STYLES else "apa"
    return {"pmid": pmid, "style": style, "citation": _cite(row, style)}


@app.get("/api/export")
@app.get("/api/export.csv")
def export_csv(stream: str = None, triage: str = None,
               pdf_status: str = None, search: str = None, source: str = None,
               scope: str = "active"):
    if scope not in {"active", "archived", "all"}:
        return JSONResponse({"error": "scope must be active, archived, or all"},
                            status_code=400)
    rows = pipe.db.list(stream=stream, triage=triage, scope=scope,
                        pdf_status=pdf_status, search=search, limit=100000,
                        enrich=True)
    if source:
        rows = [row for row in rows if source in row.get("sources", [])]
    # quick library-view download: brief columns (no per-row citation/queries)
    brief = ["paper_id", "pmid", "pmcid", "doi", "openalex_id",
             "europepmc_id", "sources", "run_ids",
             "title", "authors", "journal", "year",
             "stream", "triage_tag", "pdf_status", "pdf_source", "pdf_path",
             "abstract"]
    if scope == "all":
        brief.append("archived_at")
    body = pipe.export.to_csv(rows, fields=brief)
    headers = {"Content-Disposition": 'attachment; filename="evidica_library.csv"'}
    return StreamingResponse(iter([body]), media_type="text/csv",
                             headers=headers)


@app.post("/api/export")
def export_files(format: str = "md", stream: str = None, triage: str = None,
                 pdf_status: str = None, search: str = None, source: str = None,
                 scope: str = "active"):
    """Export the current (filtered) Library view via a native Save dialog.
    format='csv' -> one .csv of EVERY paper in view (incl. an APA citation column).
    format='md'  -> a .zip of per-stream paper notes (triaged only; round-trips
                    through Import/Sync). Untriaged papers are dropped.
    format='pdf' -> the same papers and fields as the .md bundle, as one .pdf."""
    if scope not in {"active", "archived", "all"}:
        return JSONResponse({"error": "scope must be active, archived, or all"},
                            status_code=400)
    # Archive is local organization, not part of a published note bundle.
    # Only an explicit all-scope CSV acts as the complete audit export.
    effective_scope = scope if format == "csv" else "active"
    rows = pipe.db.list(stream=stream, triage=triage, scope=effective_scope,
                        pdf_status=pdf_status, search=search, limit=100000,
                        enrich=True)
    if source:
        rows = [row for row in rows if source in row.get("sources", [])]
    papers = rows if format == "csv" else [p for p in rows if p.get("triage_tag")]
    if not papers:
        return {"error": ("No papers in the current view to export." if format == "csv"
                          else "No triaged papers in the current view to export.")}
    ext = {"csv": ".csv", "pdf": ".pdf"}.get(format, ".zip")
    default = "evidica_export.zip" if ext == ".zip" else "evidica_library" + ext
    try:
        chosen = _choose_save_path(default, WORK_DIR / "library")
    except Exception as exc:
        return {"error": f"Couldn't open a save dialog ({exc})."}
    if not chosen:
        return {"cancelled": True}
    path = Path(chosen)
    if path.suffix.lower() != ext:
        path = path.with_suffix(ext)
    try:
        if format == "csv":
            path.write_text(pipe.export.to_csv(papers), encoding="utf-8")
            return {"path": str(path), "count": len(papers)}
        if format == "pdf":
            path.write_bytes(pipe.export.to_pdf(papers, KR_FONT))
            return {"path": str(path), "count": len(papers)}
        files = pipe.export.to_markdown(papers)
        files["README.md"] = pipe.export.readme()        # explains the bundle
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for fname, content in files.items():
                z.writestr(fname, content)
        return {"path": str(path), "inside": sorted(files), "count": len(papers)}
    except OSError as exc:
        return {"error": f"Couldn't write {path}: {exc}"}


@app.post("/api/export-citations")
def export_citations(req: CiteExportReq):
    """References export (Citation tab). Two passes drop the papers that can't be
    placed: first No Tag = Drop (no triage), then No Stream = Drop (references are
    grouped by stream). Writes ONE .zip holding a markdown reference list (a .bib
    for BibTeX) + a references-only .csv (CITATION_CSV_FIELDS), both named after
    the zip and both in the chosen citation `style`."""
    from ..stages.cite import STYLES
    from ..stages.export import CITATION_CSV_FIELDS
    if req.pmids:                                        # an explicit selection
        rows = [r for r in (pipe.db.get(p) for p in req.pmids)
                if r and not r.get("archived_at")]
    else:
        rows = pipe.db.list(stream=req.stream, triage=req.triage,
                            search=req.search, scope="active", limit=100000)
    papers = [p for p in rows if p.get("triage_tag")]    # 1st pass: No Tag = Drop
    if not papers:
        return {"error": "Nothing to export: tag papers (core / keep / maybe) first."}
    papers = [p for p in papers if p.get("stream")]      # 2nd pass: No Stream = Drop
    if not papers:
        return {"error": "Nothing to export: give your tagged papers a stream first."}
    style = req.style if req.style in STYLES else "apa"
    try:
        chosen = _choose_save_path("evidica_citations.zip", WORK_DIR / "references")
    except Exception as exc:
        return {"error": f"Couldn't open a save dialog ({exc})."}
    if not chosen:
        return {"cancelled": True}
    path = Path(chosen)
    if path.suffix.lower() != ".zip":
        path = path.with_suffix(".zip")
    stem = path.stem or "evidica_citations"
    refs = ((f"{stem}.bib", pipe.export.to_bibtex(papers)) if style == "bibtex" else
            (f"{stem}.md", pipe.export.to_markdown_citations_single(papers, style)))
    try:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(*refs)
            z.writestr(f"{stem}.csv", pipe.export.to_csv(papers, style,
                                                         fields=CITATION_CSV_FIELDS))
        return {"path": str(path), "count": len(papers),
                "inside": [refs[0], f"{stem}.csv"]}
    except OSError as exc:
        return {"error": f"Couldn't write {path}: {exc}"}


# ---- actions ----------------------------------------------------------
@app.get("/api/search/providers")
def search_providers():
    return {"providers": pipe.search.providers()}


@app.post("/api/search/providers/{provider_id}/check")
def check_search_provider(provider_id: str):
    try:
        return {"provider": pipe.search.check_provider(provider_id)}
    except ProviderError as exc:
        return JSONResponse({"error": exc.message, "code": exc.code},
                            status_code=400)


@app.get("/api/search/plan")
def get_search_plan(stream: str = None, plan_id: str = None):
    return pipe.search.get_plan(stream=(stream or None), plan_id=plan_id)


@app.put("/api/search/plan")
def put_search_plan(req: SearchPlanReq):
    try:
        plans = []
        for item in req.plans:
            value = item.model_dump()
            if value.get("result_limit") is None:
                value["result_limit"] = value["limit"]
            plans.append(value)
        return pipe.search.save_plan(
            plans, stream=req.stream or None, plan_id=req.plan_id, name=req.name)
    except ProviderError as exc:
        return JSONResponse({"error": exc.message, "code": exc.code},
                            status_code=400)
    except (TypeError, ValueError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@app.post("/api/search/runs")
def start_search_run(req: SearchRunReq):
    try:
        result = pipe.search.start_run(
            stream=req.stream or None, plan_id=req.plan_id,
            providers=req.providers, background=True)
        return JSONResponse({"run_id": result["run_id"],
                             "status": result["status"]}, status_code=202)
    except SearchMaintenanceConflict as exc:
        return JSONResponse({"error": str(exc), "code": exc.code},
                            status_code=409)
    except ProviderError as exc:
        return JSONResponse({"error": exc.message, "code": exc.code},
                            status_code=400)
    except (KeyError, TypeError, ValueError) as exc:
        return JSONResponse({"error": str(exc).strip("'")}, status_code=400)


@app.get("/api/search/runs")
def list_search_runs(limit: int = 20, offset: int = 0, stream: str = None):
    try:
        page_size = max(1, min(limit, 100))
        page_offset = max(0, offset)
        rows = pipe.search.list_runs(
            limit=page_size + 1,
            offset=page_offset,
            stream=stream or None,
        )
        return {
            "runs": rows[:page_size],
            "limit": page_size,
            "offset": page_offset,
            "has_more": len(rows) > page_size,
        }
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@app.get("/api/search/runs/{run_id}/export")
def export_search_run(run_id: str, format: str = "json"):
    try:
        if format.lower() == "csv":
            body = pipe.search.export_run_csv(run_id)
            headers = {"Content-Disposition":
                       f'attachment; filename="{run_id}_search_audit.csv"'}
            return StreamingResponse(iter([body]), media_type="text/csv",
                                     headers=headers)
        if format.lower() != "json":
            return JSONResponse({"error": "format must be json or csv"},
                                status_code=400)
        return pipe.search.export_run(run_id)
    except KeyError:
        return JSONResponse({"error": "search run not found"}, status_code=404)


@app.get("/api/search/runs/{run_id}")
def get_search_run(run_id: str, include_hits: bool = False):
    try:
        return pipe.search.get_run(run_id, include_hits=include_hits)
    except KeyError:
        return JSONResponse({"error": "search run not found"}, status_code=404)


@app.get("/api/dedup/candidates")
def get_dedup_candidates(status: str = "pending", limit: int = 500):
    try:
        selected_status = None if status in {"", "all"} else status
        return {"candidates": pipe.search.dedup_candidates(
            status=selected_status, limit=limit)}
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@app.patch("/api/dedup/candidates")
def patch_dedup_candidate(req: DedupDecisionReq):
    try:
        candidate = pipe.search.resolve_dedup(
            req.candidate_id, req.decision,
            resolved_paper_id=req.resolved_paper_id,
            decided_by=req.decided_by, note=req.note)
        return {"candidate": candidate}
    except KeyError as exc:
        return JSONResponse({"error": str(exc).strip("'")}, status_code=404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@app.post("/api/search")
def search(req: SearchReq):
    try:
        return pipe.search.run(query=req.query, stream=req.stream,
                               retmax=req.retmax, engine=req.engine or "pubmed")
    except SearchMaintenanceConflict as exc:
        return JSONResponse({"error": str(exc), "code": exc.code},
                            status_code=409)
    except ProviderError as exc:
        return JSONResponse({"error": exc.message, "code": exc.code},
                            status_code=400)
    except (TypeError, ValueError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@app.post("/api/triage-sync")
def triage_sync():
    # one-way import (Obsidian -> Evidica); kept for the CLI/back-compat.
    return pipe.triage.run()


@app.post("/api/sync")
def sync(dry_run: bool = False):
    """Bidirectional triage sync (Obsidian <-> Evidica).

    `?dry_run=true` returns the same plan (to_db / to_md / conflicts) without
    writing anything. The UI calls that first to preview before applying.
    """
    return pipe.sync.run(dry_run=dry_run)


@app.post("/api/import-notes")
def import_notes():
    """Import papers from the scraped Obsidian notes into the library (metadata +
    triage/stream tags). A backup is taken first, so the import is undoable from
    Settings -> Restore library backup."""
    backup_path = _backup_db()
    result = pipe.ingest.run()
    if isinstance(result, dict) and "error" not in result:
        result["backup_path"] = str(backup_path) if backup_path else None
    return result


@app.post("/api/papers/{pmid}/triage")
def set_triage(pmid: str, tag: str):
    if tag not in TRIAGE_TAGS:
        return JSONResponse({"error": f"invalid triage tag: {tag!r}"},
                            status_code=400)
    if not pipe.db.get(pmid):
        return JSONResponse({"error": "unknown paper_id"}, status_code=404)
    pipe.db.update(pmid, triage_tag=tag)
    return {"ok": True, "pmid": pmid, "triage_tag": tag}


@app.post("/api/papers/{pmid}/stream")
def set_stream(pmid: str, stream: str = ""):
    """Set or clear a paper's stream from the Library dropdown. Empty clears it;
    a non-empty value must be one of the configured streams."""
    if not pipe.db.get(pmid):
        return JSONResponse({"error": "unknown paper_id"}, status_code=404)
    sid = (stream or "").strip().lower()
    if sid and sid not in {s["id"] for s in settings_effective()["search_streams"]}:
        return JSONResponse({"error": f"unknown stream: {sid!r}"}, status_code=400)
    pipe.db.update(pmid, stream=sid or None)
    return {"ok": True, "pmid": pmid, "stream": sid or None}


@app.post("/api/papers/{pmid}/download")
def download_one(pmid: str):
    row = pipe.db.get(pmid)
    if not row or row.get("archived_at"):
        return JSONResponse({"error": "unknown paper_id"}, status_code=404)
    status, path, source = pipe.download.fetch_one(row)
    pipe.db.update(pmid, pdf_status=status, pdf_path=path, pdf_source=source)
    return {"pmid": pmid, "pdf_status": status, "source": source}


# ---- background download jobs (so the UI can show a progress bar) -----
@app.post("/api/download")
def start_download(req: DownloadReq):
    if req.pmids:
        seen, targets = set(), []
        for pmid in req.pmids:
            if pmid in seen:
                continue
            seen.add(pmid)
            row = pipe.db.get(pmid)
            if (row and not row.get("archived_at")
                    and row.get("pdf_status") != PdfStatus.DOWNLOADED.value):
                targets.append(row)
    else:
        targets = pipe.db.list(triage=req.triage, stream=req.stream,
                               pdf_status=PdfStatus.NONE.value, scope="active")
        if req.limit:
            targets = targets[:req.limit]
    job_id = uuid.uuid4().hex[:8]
    JOBS[job_id] = {"total": len(targets), "done": 0, "downloaded": 0,
                    "manual": 0, "failed": 0, "finished": not targets,
                    "cancel": False, "stopped": False}
    threading.Thread(target=_run_download, args=(job_id, targets),
                     daemon=True).start()
    return {"job_id": job_id, "total": len(targets)}


def _run_download(job_id: str, targets: list[dict]):
    job = JOBS[job_id]
    for row in targets:
        if job.get("cancel"):           # Stop pressed -> halt after the current paper
            job["stopped"] = True
            break
        try:
            status, path, source = pipe.download.fetch_one(row)
            pipe.db.update(row["pmid"], pdf_status=status,
                           pdf_path=path, pdf_source=source)
        except Exception as exc:
            status, path, source = PdfStatus.FAILED.value, None, "error"
            pipe.db.update(row["pmid"], pdf_status=status,
                           pdf_path=path, pdf_source=source)
            pipe.db.log(row.get("pmid"), "download", f"failed: {exc}")
        job["done"] += 1
        if status == PdfStatus.DOWNLOADED.value:
            job["downloaded"] += 1
        elif status == PdfStatus.MANUAL_NEEDED.value:
            job["manual"] += 1
        else:
            job["failed"] += 1
    job["finished"] = True


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    return JOBS.get(job_id) or JSONResponse({"error": "unknown job"},
                                            status_code=404)


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    """Stop a running download after the current paper; what's done is kept
    (re-running Download picks up the remaining papers)."""
    job = JOBS.get(job_id)
    if not job:
        return JSONResponse({"error": "unknown job"}, status_code=404)
    job["cancel"] = True
    return {"ok": True}


# ---- PDF maintenance: repair foreign paths, index everything ----------
class RepairReq(BaseModel):
    apply: bool = False


@app.post("/api/pdfs/repair")
def repair_pdf_paths(req: RepairReq):
    """Bring PDFs home. Rows whose pdf_path points outside the current work
    folder (e.g. a previous Evidica install) are copied into `pdfs/` and
    repointed; rows whose file no longer exists anywhere fall back to
    `manual_needed` so the Library tells the truth. Call with
    `{"apply": false}` first to preview what would change."""
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    home = PDF_DIR.resolve()
    to_copy, missing = [], []
    local_ok = 0
    for row in pipe.db.list(scope="all", limit=100000):
        raw = row.get("pdf_path")
        if not raw:
            continue
        path = Path(raw)
        if path.is_file():
            if path.parent.resolve() == home:
                local_ok += 1
            else:
                to_copy.append({"pmid": row["pmid"], "from": str(path),
                                "to": str(PDF_DIR / path.name)})
        else:
            missing.append({"pmid": row["pmid"], "path": str(path)})
    summary = {"applied": bool(req.apply), "local_ok": local_ok,
               "to_copy": len(to_copy), "missing": len(missing),
               "copy": to_copy, "missing_papers": missing}
    if not req.apply:
        return summary
    copied = reused = errors = 0
    for item in to_copy:
        src, dest = Path(item["from"]), Path(item["to"])
        try:
            if dest.is_file() and dest.stat().st_size != src.stat().st_size:
                # same name, different bytes -> keep both, disambiguate ours
                dest = dest.with_name(f"{item['pmid']}_{dest.name}")
            if dest.is_file():
                reused += 1
            else:
                shutil.copy2(src, dest)
                copied += 1
            pipe.db.update(item["pmid"], pdf_path=str(dest))
            pipe.db.log(item["pmid"], "pdf", f"repair: repointed from {src}")
        except OSError as exc:
            item["error"] = str(exc)
            errors += 1
    for item in missing:
        pipe.db.update(item["pmid"], pdf_status=PdfStatus.MANUAL_NEEDED.value,
                       pdf_path=None, pdf_source=None)
        pipe.db.log(item["pmid"], "pdf", f"repair: file gone, back to manual ({item['path']})")
    summary.update(copied=copied, reused=reused, errors=errors)
    return summary


@app.post("/api/index/all")
def start_index_all():
    """Index every downloaded PDF that is new, changed, or previously failed.
    The bulk version of POST /api/papers/{pmid}/index, run as a progress job
    (poll GET /api/jobs/{job_id}; cancel works like the download job)."""
    docs = evidence_index.documents()
    targets = []
    # ponytail: sha check at start is O(library size); stream it into the job
    # thread if libraries ever reach thousands of PDFs.
    for row in pipe.db.list(scope="active", pdf_status=PdfStatus.DOWNLOADED.value,
                            limit=100000):
        raw = row.get("pdf_path")
        if not raw or not Path(raw).is_file():
            continue
        doc = docs.get(row["pmid"])
        if (doc and doc.get("status") == "ready"
                and doc.get("sha256") == sha256_file(raw)):
            continue                      # indexed and unchanged, skip
        targets.append((row["pmid"], raw,
                        (doc or {}).get("original_name") or Path(raw).name))
    job_id = uuid.uuid4().hex[:8]
    JOBS[job_id] = {"total": len(targets), "done": 0, "indexed": 0,
                    "needs_ocr": 0, "failed": 0, "finished": not targets,
                    "cancel": False, "stopped": False}
    threading.Thread(target=_run_index_all, args=(job_id, targets),
                     daemon=True).start()
    return {"job_id": job_id, "total": len(targets)}


def _run_index_all(job_id: str, targets: list[tuple[str, str, str]]):
    job = JOBS[job_id]
    for pmid, path, original_name in targets:
        if job.get("cancel"):           # Stop pressed -> halt after current PDF
            job["stopped"] = True
            break
        try:
            document = index_pdf(evidence_index, pmid, Path(path), original_name)
            if document.get("status") == "ready":
                job["indexed"] += 1
            else:
                job["needs_ocr"] += 1
        except Exception as exc:
            job["failed"] += 1
            pipe.db.log(pmid, "index", f"failed: {exc}")
        job["done"] += 1
    job["finished"] = True
