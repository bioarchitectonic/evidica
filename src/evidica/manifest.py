"""Project an exported Evidence Chain to an Evidence Manifest (`evidica manifest`).

The export is the only source of recorded facts. What an export does not hold
(the project id, the public labels of the contributors, the statements on
assistance, the license) comes from a sidecar JSON file in the manifest's own
shape. No database is read, and nothing is written unless the export verifies
and the manifest passes every check.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .evidence_chain import EVIDENCE_ROLES
from .report import table_cell
from .verify import load_export, printable, report_text, verify_export

MANIFEST_FORMAT = "evidica-evidence-manifest"
MANIFEST_VERSION = "0.2-draft"
ROLES = tuple(role for role in EVIDENCE_ROLES if role != "Unclassified")
PERSISTENT_SCHEMES = {"pmid", "doi", "pmcid", "openalex", "url"}
ISO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
HEX = re.compile(r"[0-9a-f]{64}")
# After any character but a letter, a digit or a dot. So a path behind
# "file://" or "PDF:" is found, and the "/home/" inside a web address is not.
PATH_LIKE = re.compile(r"(^|[^\w.])(/Users/|/home/|~/|[A-Za-z]:\\)")
EMAIL_LIKE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


class ManifestError(ValueError):
    """The manifest cannot be written. `problems` says why, one line each."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def _iso(stamp: float) -> str:
    return datetime.fromtimestamp(float(stamp), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _discovery(step: dict) -> dict:
    """How a source came into the library: its origin, or the search that found it.
    The rest of the export's trace (dedup decisions, their notes) stays behind."""
    if step.get("origin"):
        return {"origin": step["origin"]}
    found = {"origin": "search_run", "provider": step["provider"], "query": step.get("query")}
    if step.get("created_at") is not None:
        found["run_at"] = _iso(step["created_at"])
    return found


def project(data: dict, sidecar: dict, *, include_notes: bool = False,
            now: float | None = None) -> dict:
    """The manifest for a verified export. Raises ManifestError when the
    sidecar leaves out something only the researcher can state."""
    stamp = _iso(time.time() if now is None else now)
    problems: dict[str, None] = {}          # an ordered set
    not_provided, redactions = [], []
    given = sidecar.get("project") or {}

    contributors, label_of = [], {}
    for person in given.get("contributors") or []:
        contributors.append({key: person[key] for key in ("label", "role", "orcid")
                             if person.get(key)})
        for name in person.get("recorded_as") or [person.get("label")]:
            label_of[name] = person.get("label")
    if not contributors:
        problems["the sidecar has to list project.contributors"] = None

    def label(actor):
        """The public label that replaces an actor name of the export."""
        if actor not in label_of:
            problems[f"no contributor in the sidecar covers the actor name {actor!r}; "
                     "list it under that contributor's recorded_as"] = None
        return label_of.get(actor)

    runs = {run["id"]: run for run in data.get("search_runs") or []}
    sources, claims = {}, []
    for group in data["groups"]:
        if group.get("archived_at") is not None:
            continue
        items = []
        for item in group["evidence"]:
            paper, source_id = item.get("paper") or {}, item["source_id"]
            if source_id not in sources:
                identifiers = [{"scheme": entry["scheme"], "value": entry["value"]}
                               for entry in item.get("identifiers") or []]
                if paper.get("doi") and not any(e["scheme"] == "doi" for e in identifiers):
                    identifiers.append({"scheme": "doi", "value": paper["doi"]})
                source = {"source_id": source_id, "identifiers": identifiers,
                          "title": paper.get("title") or ""}
                for key in ("authors", "journal", "year"):
                    if paper.get(key):
                        source[key] = paper[key]
                source["document_sha256"] = item["document_sha256"]
                source["source_status_at_export"] = item["source_status"]
                sources[source_id] = source
            locator = {key: value for key, value in (
                ("page", item.get("page")), ("section", item.get("section")),
                ("boxes", item.get("boxes"))) if value}
            if item.get("page_width") and item.get("page_height"):
                locator["page_size"] = [item["page_width"], item["page_height"]]
            entry = {"evidence_id": item["id"], "source_id": source_id,
                     "role": item["evidence_role"], "locator": locator,
                     "quote_sha256": _sha256(item["quote"]),
                     "added_at": _iso(item["created_at"]),
                     "added_by": label(item["added_by"])}
            note = (item.get("note") or "").strip()
            if note and include_notes:
                entry["note"] = note
            elif note:
                redactions.append({
                    "path": f"claims[{len(claims)}].evidence[{len(items)}].note",
                    "reason": "evidence notes were not included in this manifest"})
            run = runs.get(item.get("passage_search_run_id"))
            if run:
                entry["retrieval"] = {"query": run["query"], "algorithm": run["algorithm"],
                                      "rank": item.get("search_rank"),
                                      "run_at": _iso(run["created_at"])}
            discovery = [_discovery(step) for step in item.get("provenance") or []
                         if step.get("origin") or step.get("provider")]
            if discovery:
                entry["discovery"] = discovery
            items.append(entry)
        claim = {"claim_id": group["id"], "label": group.get("label") or "",
                 "text": group["claim"]["claim_text"],
                 "text_sha256": group["claim"]["claim_hash"],
                 "version": group["current_version"],
                 "status": group["effective_status"]}
        if group.get("reviewed_at") is not None:
            claim["reviewed_at"] = _iso(group["reviewed_at"])
            claim["reviewed_by"] = label(group["reviewed_by"])
        claim["created_at"] = _iso(group["claim"]["created_at"])
        claim["evidence"] = items
        claims.append(claim)

    stated = sidecar.get("computational_assistance") or {}
    assistance = {}
    retrieval = stated.get("retrieval") or (
        ", ".join(sorted({run["algorithm"] for run in runs.values()})) + " (local)"
        if runs else None)
    if retrieval:
        assistance["retrieval"] = retrieval
    for key in ("evidence_decisions", "claim_drafting"):
        value = stated.get(key)
        if isinstance(value, dict) and isinstance(value.get("generative_ai"), bool):
            assistance[key] = value
        else:
            # Never filled in here: only the researcher knows, whatever tool wrote the record.
            problems[f"the sidecar has to state computational_assistance.{key}.generative_ai "
                     "as true or false"] = None
    if stated.get("other"):
        assistance["other"] = stated["other"]
    assistance["statement"] = stated.get("statement")
    for path, value in (("project.id", given.get("id")), ("license", sidecar.get("license")),
                        ("computational_assistance.statement", stated.get("statement"))):
        if not isinstance(value, str) or not value.strip():
            problems[f"the sidecar has to give {path}"] = None
    if problems:
        raise ManifestError(list(problems))

    described = {"id": given["id"], "title": given.get("title") or data["manuscript"]["title"]}
    for key in ("research_question", "related_identifiers"):
        if given.get(key):
            described[key] = given[key]
    described["contributors"] = contributors
    for block, value, reason in (
            ("project.research_question", given.get("research_question"),
             "an export does not hold it, and the sidecar does not give it"),
            ("search_strategy", sidecar.get("search_strategy"),
             "the Evidence Chain export does not hold the library's search history, "
             "and the sidecar does not give it"),
            ("screening", sidecar.get("screening"),
             "the Evidence Chain export does not hold screening decisions, "
             "and the sidecar does not give it"),
            ("claims[].evidence[].retrieval", "search_runs" in data,
             "the export was written before Evidica 1.2.6 and has no search runs"),
            ("computational_assistance.retrieval", retrieval,
             "the export has no search runs, and the sidecar does not give it")):
        if not value:
            not_provided.append({"block": block, "reason": reason})

    audit = data["audit"]
    reviewed = [claim for claim in claims if claim["status"] == "reviewed"]
    complete = bool(claims) and len(reviewed) == len(claims) and all(
        claim["evidence"] for claim in claims)
    manifest = {
        "manifest_format": MANIFEST_FORMAT,
        "manifest_version": MANIFEST_VERSION,
        "generated_at": stamp,
        "generator": {"name": "Evidica", "version": __version__},
        "source_record": {"format": data["format"], "exported_at": _iso(data["generated_at"]),
                          "generator": data.get("generator")},
        "completeness": "complete" if complete else "incomplete",
        "license": sidecar["license"],
        "project": described,
        "computational_assistance": assistance,
    }
    for key in ("search_strategy", "screening"):
        if sidecar.get(key):
            manifest[key] = sidecar[key]
    manifest.update(
        sources=list(sources.values()), claims=claims,
        # Called for an export that passed `evidica verify`, so verified is true here.
        integrity={"event_count": audit["event_count"], "head_hash": audit["head_hash"],
                   "verified": True, "verified_at": stamp, "model": "tamper-evident",
                   "events_included": False},
        redactions=redactions, not_provided=not_provided)
    return manifest


def _leaves(value, path=""):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _leaves(item, f"{path}.{key}" if path else key)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _leaves(item, f"{path}[{index}]")
    else:
        yield path, value


def check_manifest(manifest: dict) -> list[str]:
    """The problems of a projected manifest that the projection cannot rule out
    by itself, because they sit in text from the export or the sidecar. An
    empty list means it may be written. The whole shape is in the JSON Schema
    file, and a test holds the projection to it."""
    problems = []
    for path, value in _leaves(manifest):
        name = path.rsplit(".", 1)[-1]
        text = value if isinstance(value, str) else ""
        if name.endswith("_at") and not ISO.fullmatch(text):
            problems.append(f"{path} is not a UTC time like 2026-12-27T07:08:12Z")
        if (name.endswith("sha256") or name == "head_hash") and not HEX.fullmatch(text):
            problems.append(f"{path} is not 64 lowercase hex characters")
        if PATH_LIKE.search(text):
            problems.append(f"{path} looks like a file path")
        if EMAIL_LIKE.search(text):
            problems.append(f"{path} looks like an email address")
        if re.search(r"(^|\.)(manuscript|body)(\.|\[|$)", path):
            problems.append(f"{path}: a manifest carries no manuscript text")
    for source in manifest["sources"]:
        if not any(entry["scheme"] in PERSISTENT_SCHEMES for entry in source["identifiers"]):
            problems.append(f"source {source['source_id']} has no persistent identifier "
                            "(pmid, doi, pmcid, openalex or url)")
    for index, claim in enumerate(manifest["claims"]):
        if claim["status"] not in ("reviewed", "draft", "needs_review"):
            problems.append(f"claims[{index}].status is not reviewed, draft or needs_review")
        for number, item in enumerate(claim["evidence"]):
            if item["role"] not in ROLES:
                problems.append(f"claims[{index}].evidence[{number}].role is {item['role']!r}; "
                                "an evidence item needs a role before it can be released")
    return problems


def manifest_markdown(manifest: dict) -> str:
    """The manifest as a page to read. The JSON is the record."""
    claims, integrity = manifest["claims"], manifest["integrity"]
    number = {source["source_id"]: f"S{index}"
              for index, source in enumerate(manifest["sources"], 1)}
    reviewed = sum(claim["status"] == "reviewed" for claim in claims)
    assistance = manifest["computational_assistance"]
    writer = manifest["generator"]
    left_out = {entry["path"] for entry in manifest["redactions"]}
    lines = [
        f"# Evidence Manifest: {manifest['project']['title']}", "",
        f"- Manifest: `{manifest['manifest_format']}` {manifest['manifest_version']}, "
        f"written {manifest['generated_at']} by {writer['name']} {writer['version']}",
        f"- Source record: `{manifest['source_record']['format']}`, "
        f"exported {manifest['source_record']['exported_at']}",
        f"- Completeness: **{manifest['completeness']}** "
        f"({reviewed} of {len(claims)} claims reviewed)",
        f"- Integrity: {integrity['event_count']} events, head hash `{integrity['head_hash']}`, "
        f"source record verified {integrity['verified_at']}. The events are not in this "
        "manifest, so the chain is recomputed from the source record.",
        f"- License of this manifest: {manifest['license']}", "",
        "## Claims and evidence", ""]
    for index, claim in enumerate(claims):
        review = (f", reviewed by {claim['reviewed_by']} at {claim['reviewed_at']}"
                  if claim.get("reviewed_at") else "")
        lines += [f"### C{index + 1}. {claim['label'] or claim['claim_id']}", "",
                  f"Status: {claim['status']} · version {claim['version']}{review}", "",
                  claim["text"], ""]
        for place, item in enumerate(claim["evidence"]):
            locator = item["locator"]
            where = ", ".join(str(part) for part in (
                f"page {locator['page']}" if locator.get("page") else "",
                locator.get("section")) if part)
            lines.append(f"- **{item['role']}** · {number[item['source_id']]}"
                         f"{', ' + where if where else ''} · passage hash "
                         f"`{item['quote_sha256'][:12]}`")
            if item.get("note"):
                lines.append(f"  Note: {item['note']}")
            elif f"claims[{index}].evidence[{place}].note" in left_out:
                lines.append("  Note: not included in this manifest")
            if item.get("retrieval"):
                lines.append(f"  Found with: `{item['retrieval']['query']}` "
                             f"({item['retrieval']['algorithm']}, rank {item['retrieval']['rank']})")
        lines.append("")
    lines += ["## Sources", "", "| | Source | Identifiers | File hash | At export |",
              "| --- | --- | --- | --- | --- |"]
    for source in manifest["sources"]:
        cite = " ".join(str(part) for part in (
            source.get("authors"), f"({source['year']})." if source.get("year") else "",
            source["title"].rstrip(".") + ".", source.get("journal")) if part)
        identifiers = ", ".join(f"{entry['scheme']} {entry['value']}"
                                for entry in source["identifiers"])
        lines.append(f"| {number[source['source_id']]} | {table_cell(cite)} | "
                     f"{table_cell(identifiers)} | "
                     f"`{(source.get('document_sha256') or '')[:12]}` | "
                     f"{source.get('source_status_at_export', '')} |")
    lines += ["", "## Assistance", ""]
    if assistance.get("retrieval"):
        lines.append(f"- Retrieval: {assistance['retrieval']}")
    for key, title in (("evidence_decisions", "Evidence decisions"),
                       ("claim_drafting", "Claim drafting")):
        stated = assistance[key]
        lines.append(f"- {title}: generative AI {'used' if stated['generative_ai'] else 'not used'}"
                     f"{'. ' + stated['description'] if stated.get('description') else ''}")
    lines.append(f"- Statement: {assistance['statement']}")
    if manifest["redactions"]:
        fields = {}                 # one line per reason, however many fields share it
        for entry in manifest["redactions"]:
            fields.setdefault(entry["reason"], []).append(f"`{entry['path']}`")
        lines += ["", "## Left out", ""]
        lines += [f"- {reason} ({len(paths)}): {', '.join(paths)}"
                  for reason, paths in fields.items()]
    if manifest["not_provided"]:
        lines += ["", "## Not provided", ""]
        lines += [f"- `{entry['block']}`: {entry['reason']}" for entry in manifest["not_provided"]]
    return "\n".join(lines).rstrip() + "\n"


def write_manifest(export: str | Path, sidecar: str | Path, out: str | Path, *,
                   include_notes: bool = False) -> tuple[int, str]:
    """The `evidica manifest` command: an exit code and the text to print."""
    def say(code, *lines):
        return code, printable("\n".join(lines))       # the lines can hold text of the export

    report = verify_export(export)
    if not report["verified"]:
        return say(1, report_text(report), "", "No manifest written: a manifest must not "
                   "report more than its source record holds.")
    try:
        stated = json.loads(Path(sidecar).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return say(1, f"No manifest written: the sidecar is not a readable JSON file ({exc}).")
    try:
        manifest = project(load_export(export), stated, include_notes=include_notes)
        problems = check_manifest(manifest)
    except ManifestError as exc:
        problems = exc.problems
    except Exception as exc:
        # A value that `evidica verify` does not look at, a time that is no number for one.
        problems = [f"the export or the sidecar does not have the expected shape ({exc!r})"]
    if problems:
        return say(1, "No manifest written:", *(f"  {problem}" for problem in problems))
    files = {
        "evidence-manifest.json": json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        "evidence-manifest.md": manifest_markdown(manifest),
    }
    files["manifest.sha256"] = "".join(
        f"{_sha256(text)}  {name}\n" for name, text in files.items())
    folder = Path(out)
    existing = [name for name in files if (folder / name).exists()]
    if existing:
        return say(1, f"No manifest written: {folder} already holds {', '.join(existing)}. "
                   "Choose another folder.")
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        # As bytes: text mode on Windows would change the line ends and with them the hashes.
        (folder / name).write_bytes(text.encode("utf-8"))
    notes = sum(entry["path"].endswith(".note") for entry in manifest["redactions"])
    return say(
        0, f"Wrote {', '.join(files)} to {folder}",
        f"{len(manifest['claims'])} claims, {len(manifest['sources'])} sources, "
        f"completeness: {manifest['completeness']}",
        *([f"{notes} notes left out. Pass --include-notes to release them."] if notes else []),
        "Read the three files before you release them: this command publishes nothing.")
