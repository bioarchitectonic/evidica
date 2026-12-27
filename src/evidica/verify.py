"""Check an exported Evidence Chain from its files alone (`evidica verify`).

Reads an export zip, or the folder it was unpacked to. Opens no database and
creates no work folder.
"""
from __future__ import annotations

import hashlib
import json
import re
import zipfile
from contextlib import contextmanager
from pathlib import Path

from .evidence_chain import (EXPORT_FORMAT, EXPORT_JSON, EXPORT_MANIFEST,
                             EvidenceChainStore, chain_errors)
from .manuscript import body_sha256, canonical_json

# An export is a few megabytes. This stops an archive built to exhaust memory.
MAX_BYTES = 256 * 1024 * 1024
NOT_CHECKED = (
    "Not checked: the source PDFs are not in the export, so whether each quote is in "
    "its source was not checked. What was compared with the chain is "
    "evidence-chain.json: the claims, the evidence and its roles, the reviews, and the "
    "quote, page and file hash of evidence attached with Evidica 1.2.6 or later. The "
    "three reports (Markdown, PDF, web page) and the rest of that file, such as paper "
    "details, labels, notes of claims that are not reviewed and search records, are "
    "covered by manifest.sha256 alone, and that file can be written again.")
ARCHIVE_NOTE = (
    "This was the archive. A program that unpacks it can be made to write files that "
    "were not checked here, so run the check again on the folder after unpacking.")
# What an evidence_added event holds of the passage it froze, from 1.2.6.
PASSAGE = ("quote_sha256", "page", "document_sha256")


def printable(text: str) -> str:
    """Text for a terminal. What comes from an export is printed with every
    non-printing character replaced, so it cannot move the cursor or hide a line."""
    return "\n".join("".join(char if char.isprintable() else "?" for char in line)
                     for line in text.split("\n"))


@contextmanager
def _opened(path: Path):
    """Yield the file names of an export and a function that reads one of them."""
    if path.is_dir():
        present = {p.name: p for p in path.iterdir() if p.is_file()}
        yield set(present), lambda name: present[name].read_bytes()
    else:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            # The file that is checked has to be the one that is read after
            # unpacking. An export holds plain file names. Programs that unpack
            # drop folders, drive letters, control characters and more from other
            # names, macOS and Windows take "X" for "x", and Windows drops a dot at
            # the end, so two members could end up as one file.
            if not all(re.fullmatch(r"[A-Za-z0-9._-]+", name) for name in names):
                raise ValueError("a name in the archive is not a plain file name")
            unpacked = [name.casefold().rstrip(".") for name in names]
            if len(unpacked) != len(set(unpacked)):
                raise ValueError("two names in the archive unpack to one file")
            if sum(info.file_size for info in archive.infolist()) > MAX_BYTES:
                raise ValueError("the archive is too large to be an export")
            for name in names:
                archive.open(name).close()     # fails if the name at the data is another one

            def read(name):
                # No more than the size the archive states: the size is a claim of
                # the file, and a member can unpack to far more.
                with archive.open(name) as member:
                    return member.read(archive.getinfo(name).file_size)

            yield set(names), read


def load_export(path: str | Path) -> dict:
    """The parsed evidence-chain.json of an export zip or an unpacked export folder."""
    with _opened(Path(path)) as (names, read):
        if EXPORT_JSON not in names:
            raise ValueError(f"{EXPORT_JSON} is missing")
        return json.loads(read(EXPORT_JSON))


def _files(names, read):
    listed = {}
    for line in read(EXPORT_MANIFEST).decode("utf-8").splitlines():
        digest, name = line.split("  ", 1)
        listed[name] = digest
    problems = [] if EXPORT_JSON in listed else [f"{EXPORT_JSON} is not listed"]
    for name, digest in listed.items():
        if name not in names:
            problems.append(f"{name} is listed and missing")
        elif hashlib.sha256(read(name)).hexdigest() != digest:
            problems.append(f"{name} does not match its hash")
    summary = f"{len(listed)} files against {EXPORT_MANIFEST}"
    unlisted = sorted(names - set(listed) - {EXPORT_MANIFEST})
    if unlisted:
        summary += "; not listed there and not checked: " + ", ".join(unlisted)
    return summary, problems


def _chain(data):
    events, rebuilt = [], 0
    for event in data["events"]:
        if "event_json" not in event:      # an export from 1.2.5 or earlier
            event = {**event, "event_json": canonical_json(event["event"])}
            rebuilt += 1
        events.append(event)
    errors, head = chain_errors(events)
    hashed = []
    for index, event in enumerate(events):
        try:
            parsed = json.loads(event["event_json"])
        except ValueError:
            parsed = None
        hashed.append(parsed)
        # What an event shows next to its hash has to be what was hashed.
        if parsed != event["event"] or any(
                parsed[key] != event.get(key) for key in parsed if key != "payload"):
            errors.append({"index": index, "id": event["id"],
                           "error": "event_fields_mismatch"})
    summary = f"{len(events)} events, each hash recomputed from event_json"
    if rebuilt:
        summary = (f"{len(events)} events, each hash recomputed from the parsed event, "
                   "serialised again (this export has no event_json)")
    problems = [f"event {e['index']} ({e['id']}): {e['error']}"
                for e in sorted(errors, key=lambda e: e["index"])]
    return summary, problems, head, hashed


def chain_state(hashed) -> dict:
    """What the hashed events say about each claim: the hash of its text, whether
    it is archived, the evidence it holds with each role and, from 1.2.6, each
    frozen passage, and the review that still stands. Anyone can compute a hash
    again; nobody can change what the chain holds without changing its head hash."""
    groups = {}
    for event in hashed:
        if (not isinstance(event, dict) or not isinstance(event.get("payload"), dict)
                or event.get("group_id") is None):
            continue
        kind, payload = event.get("event_type"), event["payload"]
        group = groups.setdefault(event.get("group_id"), {
            "claim_hash": None, "archived": False, "evidence": {}, "passages": {},
            "review": None})
        if kind == "group_updated" and "archived" not in payload:
            continue                       # a new label ends no review
        group["review"] = None             # every other decision does
        if kind in ("group_created", "group_reanchored"):
            group["claim_hash"] = payload.get("claim_hash")
        elif kind == "group_updated":
            group["archived"] = bool(payload["archived"])
        elif kind in ("evidence_added", "evidence_updated") and "evidence_role" in payload:
            group["evidence"][payload.get("link_id")] = payload["evidence_role"]
            if kind == "evidence_added":
                group["passages"][payload.get("link_id")] = {
                    key: payload[key] for key in PASSAGE if key in payload}
        elif kind == "evidence_removed":
            group["evidence"].pop(payload.get("link_id"), None)
        elif kind == "group_reviewed":
            group["review"] = payload.get("review_basis_hash")
    return groups


def _audit(data, count, head):
    audit = data["audit"]
    problems = []
    if audit["event_count"] != count:
        problems.append(f"the audit block counts {audit['event_count']} events, "
                        f"the chain has {count}")
    if audit["head_hash"] != head:
        problems.append("the audit block's head hash is not the chain's")
    return "the head hash and the event count against the export's audit block", problems


def _claims(data, state):
    shown = {group["id"] for group in data["groups"]}
    problems = [f"{group_id}: the chain holds this claim and the export does not"
                for group_id in state if group_id not in shown]
    if len(shown) != len(data["groups"]):
        problems.append("a claim is listed twice")
    for group in data["groups"]:
        claim, held = group["claim"], state.get(group["id"])
        if body_sha256(claim["claim_text"]) != claim["claim_hash"]:
            problems.append(f"{group['id']}: the claim text does not match its hash")
        elif held is None or held["claim_hash"] != claim["claim_hash"]:
            problems.append(f"{group['id']}: the claim is not the one the chain records")
        elif (group.get("archived_at") is not None) != held["archived"]:
            problems.append(f"{group['id']}: archived in the export and not in the chain, "
                            "or the other way round")
    return f"{len(data['groups'])} claims against their hashes and the chain", problems


def _same(shown, held) -> bool:
    """Equal as JSON values. Python takes True for 1, the check in the page does not."""
    return shown == held and isinstance(shown, bool) == isinstance(held, bool)


def _evidence(data, state):
    problems, count, frozen = [], 0, 0
    for group in data["groups"]:
        held = state.get(group["id"]) or {}
        shown = {item["id"]: item["evidence_role"] for item in group["evidence"]}
        count += len(group["evidence"])
        # An id listed twice would hide one of the two items behind the other.
        if len(shown) != len(group["evidence"]) or shown != held.get("evidence", {}):
            problems.append(f"{group['id']}: the evidence items or their roles are not "
                            "the ones the chain holds")
            continue
        for item in group["evidence"]:
            passage = held["passages"].get(item["id"])
            if not passage:
                continue                   # attached before 1.2.6: the event holds no passage
            frozen += 1
            quote = item["quote"]         # hashed as text only: what is no text matches nothing
            shown_passage = {"quote_sha256": body_sha256(quote) if isinstance(quote, str) else None,
                             "page": item["page"], "document_sha256": item["document_sha256"]}
            if not all(_same(shown_passage[key], value) for key, value in passage.items()):
                problems.append(f"{group['id']}: the quote, the page or the file hash of "
                                f"{item['id']} is not the one the chain holds")
    return (f"{count} evidence items and their roles against the chain, and the quote, "
            f"page and file hash of {frozen} of them", problems)


def _reviews(data, state):
    # The basis is recorded at review, and every later decision on the claim but
    # a new label ends the review. So a reviewed claim needs a review that still
    # stands in the chain, and its basis has to recompute from the content.
    problems = []
    reviewed = [group for group in data["groups"]
                if "reviewed" in (group["status"], group.get("effective_status"))]
    for group in reviewed:
        basis = group.get("review_basis_hash")
        if EvidenceChainStore._review_basis(group, group["evidence"]) != basis:
            problems.append(f"{group['id']}: the review basis does not match the reviewed content")
        elif (state.get(group["id"]) or {}).get("review") != basis:
            problems.append(f"{group['id']}: the chain holds no standing review for this claim")
    # "complete" is the export's word for: every claim that is not archived is
    # reviewed, and there is one. Versions up to 1.2.5 also counted archived
    # claims, so their exports can say less than this rule and never more.
    active = [group for group in data["groups"] if group.get("archived_at") is None]
    if data.get("verification_status") == "complete" and not (
            active and all(group.get("effective_status") == "reviewed" for group in active)):
        problems.append("the export calls itself complete, and not every claim is reviewed")
    return (f"{len(reviewed)} reviewed claims against their review basis and the chain",
            problems)


def verify_export(path: str | Path) -> dict:
    """Run every check on an export and return the result as plain data."""
    report = {"export": str(path), "verified": False}
    try:
        with _opened(Path(path)) as (names, read):
            for needed in (EXPORT_MANIFEST, EXPORT_JSON):
                if needed not in names:
                    raise ValueError(f"{needed} is missing")
            data = json.loads(read(EXPORT_JSON))
            if data.get("format") != EXPORT_FORMAT:
                raise ValueError(f"the format is {data.get('format')!r}, not {EXPORT_FORMAT!r}")
            files = _files(names, read)
        *chain, head, hashed = _chain(data)
        state = chain_state(hashed)
        results = {"files": files, "chain": chain,
                   "audit": _audit(data, len(hashed), head),
                   "claims": _claims(data, state), "evidence": _evidence(data, state),
                   "reviews": _reviews(data, state)}
    except Exception as exc:
        # Whatever a damaged or made-up file does, the answer is "not an export".
        report["error"] = f"not a readable Evidence Chain export ({exc!r})"
        return report
    report.update(
        format=EXPORT_FORMAT, generator=data.get("generator"), event_count=len(hashed),
        head_hash=head,
        checks=[{"check": name, "ok": not problems, "summary": summary,
                 "problems": problems}
                for name, (summary, problems) in results.items()],
        not_checked=NOT_CHECKED if Path(path).is_dir() else f"{NOT_CHECKED} {ARCHIVE_NOTE}")
    report["verified"] = all(check["ok"] for check in report["checks"])
    return report


def report_text(report: dict) -> str:
    """The report for a terminal."""
    lines = [report["export"]]
    if "error" in report:
        lines.append(f"NOT verified: {report['error']}")
    else:
        writer = report["generator"] if isinstance(report["generator"], dict) else {}
        lines += [
            f"{report['format']}, written by "
            + (f"{writer.get('name')} {writer.get('version', '')}".strip() if writer.get("name")
               else "a version that did not record itself (before 1.2.6)"), ""]
        for check in report["checks"]:
            lines.append(f"  {'ok  ' if check['ok'] else 'FAIL'}  "
                         f"{check['check']:9}{check['summary']}")
            lines += [f"        {problem}" for problem in check["problems"]]
        failed = sum(not check["ok"] for check in report["checks"])
        lines += ["", f"Head hash: {report['head_hash'] or '(no events)'}",
                  "Verified." if report["verified"] else
                  f"NOT verified: {failed} of {len(report['checks'])} checks failed.",
                  report["not_checked"]]
    return printable("\n".join(lines))
