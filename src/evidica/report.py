"""The Evidence Chain reports: one content, written as a PDF, as Markdown and as
a web page.

All three are drawn from `report_view(data)`, so they cannot say different
things: a summary of the export, the claims with their evidence, the sources,
and the decision history with times and hash prefixes.
"""
from __future__ import annotations

import html
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

STATUS = {"reviewed": "Reviewed", "needs_review": "Needs review", "draft": "Draft",
          "archived": "Archived"}
DECISIONS = {"group_created": "Claim created", "group_reanchored": "Claim linked again",
             "group_reviewed": "Reviewed", "evidence_added": "Evidence attached",
             "evidence_updated": "Evidence changed", "evidence_removed": "Evidence removed",
             "citation_repaired": "Citation repaired"}
VERIFY = "evidica verify <this export, as a zip or a folder>"
CLOSING = ("The source PDFs are not part of this export. The hashes show that the record "
           "agrees with itself. To know that it is the record that was written, compare "
           "the head hash with one recorded somewhere else.")


def _when(stamp, seconds: bool = False) -> str:
    form = "%Y-%m-%d %H:%M:%S" if seconds else "%Y-%m-%d %H:%M"
    return datetime.fromtimestamp(float(stamp), timezone.utc).strftime(form)


def table_cell(value) -> str:
    """A text for a cell of a Markdown table: one line, and no bar that would end the cell."""
    return str(value).replace("|", "\\|").replace("\n", " ")


def _decision(event: dict) -> tuple[str, str]:
    payload = (event.get("event") or {}).get("payload") or {}
    kind = event["event_type"]
    if kind == "group_updated":
        if "archived" in payload:
            return ("Claim archived" if payload["archived"] else "Claim restored"), ""
        return "Claim renamed", str(payload.get("label") or "")
    if kind == "group_reanchored":
        return DECISIONS[kind], f"version {payload.get('version')}"
    return DECISIONS.get(kind, kind), str(payload.get("evidence_role") or "")


def report_view(data: dict) -> dict:
    """What both reports show, worked out once from the export data."""
    groups = data["groups"]
    number = {group["id"]: f"C{index}" for index, group in enumerate(groups, 1)}
    sources: dict[str, dict] = {}
    claims = []
    for group in groups:
        status = group["effective_status"]
        if group.get("reviewed_by") and group.get("reviewed_at") and status == "reviewed":
            review = f"reviewed by {group['reviewed_by']}, {_when(group['reviewed_at'])} UTC"
        elif group.get("review_blockers"):
            review = "not reviewed: " + ", ".join(group["review_blockers"]).replace("_", " ")
        else:
            review = "not reviewed"
        evidence = []
        for item in group["evidence"]:
            paper = item.get("paper") or {}
            source = sources.setdefault(item["source_id"], {
                "number": f"S{len(sources) + 1}",
                "cite": " ".join(part for part in (
                    str(paper.get("authors") or ""),
                    f"({paper['year']})." if paper.get("year") else "",
                    str(paper.get("title") or item["source_id"]).rstrip(".") + ".") if part),
                "journal": str(paper.get("journal") or ""),
                "identifiers": [f"{entry.get('scheme', '').upper()} {entry.get('value', '')}"
                                for entry in item.get("identifiers") or []]
                or ([f"DOI {paper['doi']}"] if paper.get("doi") else []),
                "hash": str(item.get("document_sha256") or "")[:12],
                "status": str(item.get("source_status") or ""),
                "claims": []})
            if number[group["id"]] not in source["claims"]:
                source["claims"].append(number[group["id"]])
            evidence.append({
                "role": item["evidence_role"], "source": source["number"],
                "cite": source["cite"],
                "place": " · ".join(part for part in (
                    f"Page {item['page']}" if item.get("page") else "",
                    str(item.get("section") or ""),
                    f"file at export: {item.get('source_status')}") if part),
                "quote": str(item.get("quote") or ""), "note": str(item.get("note") or "")})
        claims.append({"number": number[group["id"]], "label": group.get("label") or group["id"],
                       "status": status, "version": group["current_version"], "review": review,
                       "text": (group.get("claim") or {}).get("claim_text") or "",
                       "evidence": evidence})
    history = []
    for event in data.get("events", []):
        decision, detail = _decision(event)
        history.append({"time": _when(event["created_at"], seconds=True), "decision": decision,
                        "detail": detail, "claim": number.get(event.get("group_id"), ""),
                        "actor": str(event.get("actor_name") or ""),
                        "role": str(event.get("actor_role") or ""),
                        "hash": str(event.get("event_hash") or "")[:10]})
    audit, writer = data["audit"], data.get("generator")
    active = [claim for claim in claims if claim["status"] != "archived"]
    reviewed = sum(claim["status"] == "reviewed" for claim in active)
    return {
        "title": data["manuscript"].get("title") or "Untitled manuscript",
        "exported": _when(data["generated_at"]) + " UTC",
        "complete": data["verification_status"] == "complete",
        "reviewed": f"{reviewed} of {len(active)} claims reviewed",
        "events": f"{audit['event_count']} events",
        "chain": "chain valid" if audit["valid"] else "chain NOT valid",
        "writer": f"{writer['name']} {writer['version']}" if writer else "not recorded",
        "head": audit["head_hash"] or "",
        "claims": claims, "sources": list(sources.values()), "history": history,
    }


def evidence_chain_markdown(data: dict) -> str:
    view = report_view(data)
    state = "Complete" if view["complete"] else "Incomplete"
    lines = [f"# Evidence Chain: {view['title']}", "",
             "| | |", "| --- | --- |",
             f"| Exported | {view['exported']} |",
             f"| Completeness | **{state}**, {view['reviewed']} |",
             f"| Decision history | {view['events']}, {view['chain']} |",
             f"| Written by | {view['writer']} |",
             f"| Head hash | `{view['head'] or 'no events'}` |",
             f"| Check this export | `{VERIFY}` |", "",
             "## Claims and evidence", ""]
    for claim in view["claims"]:
        lines += [f"### {claim['number']}. {claim['label']} ({STATUS.get(claim['status'], claim['status'])})",
                  "", f"Claim version {claim['version']} · {claim['review']}", "",
                  claim["text"], ""]
        for item in claim["evidence"]:
            lines += [f"- **{item['role']}** · {item['source']} {item['cite']}",
                      f"  {item['place']}", "",
                      *(f"  > {line}" for line in item["quote"].splitlines() or [""]), "",
                      f"  Note: {item['note'] or 'none'}", ""]
    lines += ["## Sources", "",
              "| | Source | Identifiers | File hash | At export | Used in |",
              "| --- | --- | --- | --- | --- | --- |"]
    lines += [f"| {source['number']} | {table_cell(source['cite'] + ' ' + source['journal'])} | "
              f"{table_cell(', '.join(source['identifiers']))} | `{source['hash']}` | "
              f"{source['status']} | {', '.join(source['claims'])} |"
              for source in view["sources"]]
    lines += ["", "## Decision history", "",
              "| Time (UTC) | Decision | Claim | By | Hash |", "| --- | --- | --- | --- | --- |"]
    lines += [f"| {row['time']} | "
              f"{table_cell(row['decision'] + (': ' + row['detail'] if row['detail'] else ''))} | "
              f"{row['claim']} | {table_cell(row['actor'])} ({row['role']}) | `{row['hash']}` |"
              for row in view["history"]]
    lines += ["", CLOSING]
    return "\n".join(lines).rstrip() + "\n"


PAGE_STYLE = """
*{box-sizing:border-box}
body{margin:0 auto;max-width:860px;padding:32px 24px 48px;color:#1f2933;background:#fff;
  font:15px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,"Noto Sans KR","Apple SD Gothic Neo",sans-serif}
h1,h2,h3,p,blockquote,ul{margin:0}
code,.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:.88em}
.kicker,.kv span,h2,th,.role,.state,.note span{font-size:11px;letter-spacing:.07em;text-transform:uppercase}
.kicker,.kv span,th,.meta,.place,.note span,.dim,.closing{color:#59636e}
h1{font-size:25px;line-height:1.25;margin-top:4px}
.summary{display:grid;grid-template-columns:1fr 1fr;margin:20px 0 6px;border-top:2px solid #1f2933;
  border-bottom:1px solid #1f2933}
.kv{padding:9px 0;border-bottom:1px solid #d9ded8}
.kv.wide{grid-column:1 / -1}
.kv span{display:block}
.kv i{font-style:normal;color:#59636e}
.kv code{word-break:break-all}
#checks{list-style:none;padding:0;font-size:13px}
#checks .problem{padding-left:3.2em;color:#a34843}
.ok{color:#4f7d5d}.fail{color:#a34843;font-weight:600}.wait{color:#9c7a3c}
h2{border-bottom:2px solid #1f2933;padding-bottom:4px;margin:30px 0 12px}
.claim{border-left:3px solid #808a92;padding:0 0 2px 15px;margin-bottom:22px}
.claim.reviewed{border-left-color:#4f7d5d}.claim.needs_review{border-left-color:#9c7a3c}
.claim summary{display:flex;gap:10px;align-items:baseline;cursor:pointer;list-style:none}
.claim summary::-webkit-details-marker{display:none}
.claim summary h3{flex:1;font-size:17px}
.number{color:#59636e}
.state{font-weight:600;color:#59636e}
.claim.reviewed .state{color:#4f7d5d}.claim.needs_review .state{color:#9c7a3c}
.meta,.place{font-size:12.5px}
.text{font-size:16.5px;margin:6px 0 10px}
.evidence{display:grid;grid-template-columns:150px 1fr;column-gap:14px;border-top:1px solid #d9ded8;
  padding:9px 0}
.role{font-weight:600;color:#375a6b;padding-top:3px}
.role.contrast{color:#a34843}.role.limit{color:#9c7a3c}.role.unclassified{color:#808a92}
blockquote{margin:5px 0;font-size:14px}
.note{font-size:13.5px}.note span{margin-right:8px}
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;font-weight:600;border-bottom:1px solid #1f2933}
td,th{padding:6px 10px 6px 0;vertical-align:top}
td{border-bottom:1px solid #d9ded8}
.closing{margin-top:22px;font-size:12.5px}
@media (max-width:640px){.summary,.evidence{grid-template-columns:1fr}}
@media print{.claim summary{cursor:auto}}
"""
# Runs the check when the page opens. What it shows comes from the check alone
# and is written as text.
PAGE_START = """
(function () {
  var verdict = document.getElementById("verdict"), list = document.getElementById("checks");
  function line(text, name) {
    var item = document.createElement("li");
    item.textContent = text;
    item.className = name;
    list.appendChild(item);
  }
  try {
    var result = verifyRecord(JSON.parse(document.getElementById("record").textContent));
    verdict.textContent = result.verified ? "Verified" : "NOT verified";
    verdict.className = result.verified ? "ok" : "fail";
    result.checks.forEach(function (check) {
      line((check.ok ? "ok" : "FAIL") + "  " + check.check + ": " + check.summary, check.ok ? "ok" : "fail");
      check.problems.forEach(function (problem) { line(problem, "problem"); });
    });
  } catch (error) {
    verdict.textContent = "NOT verified: the record in this page could not be read";
    verdict.className = "fail";
  }
})();
"""
ROLE_CLASS = {"Contrasting evidence": "contrast", "Limitation": "limit",
              "Unclassified": "unclassified"}


def evidence_chain_html(data: dict) -> str:
    """One page with no outside file and no network request. It carries the
    record as JSON and checks that copy when it is opened."""
    view = report_view(data)

    def esc(value) -> str:
        return html.escape(str(value))

    state = "Complete" if view["complete"] else "Incomplete"
    parts = [f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>Evidence Chain: {esc(view["title"])}</title>
<style>{PAGE_STYLE}</style>
</head>
<body>
<header>
<p class="kicker">Evidence Chain · audit export</p>
<h1>{esc(view["title"])}</h1>
</header>
<section class="summary">
<div class="kv"><span>Exported</span><b>{esc(view["exported"])}</b></div>
<div class="kv"><span>Completeness</span><b class="{'ok' if view["complete"] else 'wait'}">{state}</b> <i>{esc(view["reviewed"])}</i></div>
<div class="kv"><span>Decision history</span><b>{esc(view["events"])}</b> <i>{esc(view["chain"])}</i></div>
<div class="kv"><span>Written by</span><b>{esc(view["writer"])}</b></div>
<div class="kv wide"><span>Head hash</span><code>{esc(view["head"] or "no events")}</code></div>
<div class="kv wide"><span>Check this export</span><code>{esc(VERIFY)}</code></div>
<div class="kv wide" role="status"><span>Checked by this page, on the copy of the record it carries</span>
<b id="verdict" class="wait">Not checked: this page needs JavaScript to check its record</b>
<ul id="checks"></ul>
<p class="meta">A page can be changed together with its own check. To check the export, run the command above, and compare the head hash with one recorded somewhere else.</p></div>
</section>
<h2>Claims and evidence</h2>"""]
    for claim in view["claims"]:
        parts.append(
            f'<details class="claim {esc(claim["status"])}" open>'
            f'<summary><span class="mono number">{esc(claim["number"])}</span>'
            f'<h3>{esc(claim["label"])}</h3>'
            f'<span class="state">{esc(STATUS.get(claim["status"], claim["status"]))}</span></summary>'
            f'<p class="meta">Claim version {esc(claim["version"])} · {esc(claim["review"])}</p>'
            f'<p class="text">{esc(claim["text"])}</p>')
        for item in claim["evidence"]:
            parts.append(
                f'<div class="evidence"><div class="role {ROLE_CLASS.get(item["role"], "")}">'
                f'{esc(item["role"])}</div><div>'
                f'<p><b>{esc(item["source"])}</b> {esc(item["cite"])}</p>'
                f'<p class="place">{esc(item["place"])}</p>'
                f'<blockquote>{esc(item["quote"])}</blockquote>'
                f'<p class="note"><span>Note</span>{esc(item["note"] or "none")}</p></div></div>')
        parts.append("</details>")
    parts.append('<h2>Sources</h2>'
                 '<table><thead><tr><th scope="col"></th><th scope="col">Source</th>'
                 '<th scope="col">Identifiers</th><th scope="col">File hash</th>'
                 '<th scope="col">At export</th><th scope="col">Used in</th></tr></thead><tbody>')
    parts += [f'<tr><td class="mono">{esc(source["number"])}</td>'
              f'<td>{esc(source["cite"])} <span class="dim">{esc(source["journal"])}</span></td>'
              f'<td class="mono">{"<br>".join(esc(entry) for entry in source["identifiers"])}</td>'
              f'<td class="mono">{esc(source["hash"])}</td><td>{esc(source["status"])}</td>'
              f'<td class="mono">{esc(", ".join(source["claims"]))}</td></tr>'
              for source in view["sources"]]
    parts.append('</tbody></table>'
                 '<h2>Decision history</h2>'
                 '<table><thead><tr>'
                 '<th scope="col">Time (UTC)</th><th scope="col">Decision</th><th scope="col">Claim</th>'
                 '<th scope="col">By</th><th scope="col">Hash</th></tr></thead><tbody>')
    parts += [f'<tr><td class="mono">{esc(row["time"])}</td>'
              f'<td>{esc(row["decision"])} <span class="dim">{esc(row["detail"])}</span></td>'
              f'<td class="mono">{esc(row["claim"])}</td>'
              f'<td>{esc(row["actor"])} <span class="dim">{esc(row["role"])}</span></td>'
              f'<td class="mono">{esc(row["hash"])}</td></tr>' for row in view["history"]]
    # The record, for the check. A "<" is written as an escape, so no text of
    # the record can end the block it sits in.
    record = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    for char in "<>&\u2028\u2029":
        record = record.replace(char, f"\\u{ord(char):04x}")
    verifier = (Path(__file__).parent / "assets" / "evidence_chain_verify.js").read_text(
        encoding="utf-8")
    parts.append(f"""</tbody></table>
<p class="closing">{esc(CLOSING)}</p>
<script type="application/json" id="record">{record}</script>
<script>
{verifier}</script>
<script>{PAGE_START}</script>
</body>
</html>
""")
    return "\n".join(parts)


INK, MUTED, LINE = "#1f2933", "#59636e", "#d9ded8"
STATUS_COLOR = {"reviewed": "#4f7d5d", "needs_review": "#9c7a3c"}
ROLE_COLOR = {"Contrasting evidence": "#a34843", "Limitation": "#9c7a3c",
              "Unclassified": "#808a92"}
FONT_FILES = {"text": "Inter-Variable.ttf", "strong": "Inter-SemiBold.ttf",
              "mono": "IBMPlexMono-Regular.ttf"}


def _fonts(font_path) -> dict:
    """The fonts of the report. Latin text is set in Inter and hashes in IBM Plex
    Mono, next to the Korean font. Without those files everything is set in the
    Korean font, as before 1.2.6."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from .util import pdf_font

    korean = pdf_font(font_path)
    names = {"text": korean, "strong": korean, "mono": korean, "korean": korean, "covered": None}
    folder = Path(font_path).parent if font_path else None
    if folder and all((folder / name).is_file() for name in FONT_FILES.values()):
        for key, name in FONT_FILES.items():
            names[key] = "Evidica" + key.title()
            pdfmetrics.registerFont(TTFont(names[key], str(folder / name)))
        # reportlab has no fallback font: a character Inter lacks is set in the Korean font.
        names["covered"] = pdfmetrics.getFont(names["text"]).face.charToGlyph
    return names


def evidence_chain_pdf(data: dict, font_path: str | Path | None = None) -> bytes:
    try:
        from reportlab.lib.colors import HexColor
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.pdfgen import canvas
        from reportlab.platypus import (Flowable, KeepTogether, Paragraph,
                                        SimpleDocTemplate, Spacer, Table, TableStyle)
    except ImportError as exc:  # pragma: no cover - packaging guard
        raise RuntimeError("PDF export requires reportlab.") from exc

    view = report_view(data)
    fonts = _fonts(font_path)
    width = A4[0] - 32 * mm
    side = 36 * mm              # the column of the role labels

    def text(value, font="text") -> str:
        """Paragraph markup for a text from the record: escaped, and with the
        runs that the Latin font lacks set in the Korean font."""
        value, covered = str(value), fonts["covered"]
        if covered is None or font == "mono":
            return escape(value).replace("\n", "<br/>")
        out, run, korean = [], [], False

        def flush():
            if run:
                part = escape("".join(run)).replace("\n", "<br/>")
                out.append(f'<font name="{fonts["korean"]}">{part}</font>' if korean else part)
                run.clear()

        for char in value:
            other = not char.isspace() and ord(char) not in covered
            if other != korean and not char.isspace():
                flush()
                korean = other
            run.append(char)
        flush()
        return "".join(out)

    def style(name, font="text", size=9.0, lead=None, color=INK, **more):
        return ParagraphStyle(name, fontName=fonts[font], fontSize=size,
                              leading=lead or size * 1.42, textColor=HexColor(color), **more)

    label = style("label", size=6.8, color=MUTED)
    body = style("body")
    small = style("small", size=7.5, color=MUTED)
    mono = style("mono", font="mono", size=7.6)
    cell = style("cell", size=7.8, lead=10.6)
    cell_mono = style("cellmono", font="mono", size=7.0, lead=10.6)
    head = style("head", font="strong", size=6.6, color=MUTED)

    def strong(value) -> str:
        return f'<font name="{fonts["strong"]}">{text(value)}</font>'

    class Barred(Flowable):
        """One flowable with a rule down its left side, in the colour of the
        claim's status. When it is split over two pages, both parts keep the rule."""

        def __init__(self, inner, color, above=0.0, below=0.0):
            super().__init__()
            self.inner, self.color, self.above, self.below = inner, color, above, below

        def wrap(self, avail_width, avail_height):
            _, inner = self.inner.wrap(avail_width - 4 * mm, avail_height)
            self.width, self.height = avail_width, inner + self.above + self.below
            return self.width, self.height

        def split(self, avail_width, avail_height):
            parts = self.inner.split(avail_width - 4 * mm, avail_height - self.above)
            if len(parts) < 2:
                return []
            return [Barred(parts[0], self.color, self.above, 0.0),
                    *(Barred(part, self.color) for part in parts[1:-1]),
                    Barred(parts[-1], self.color, 0.0, self.below)]

        def draw(self):
            self.canv.setStrokeColor(HexColor(self.color))
            self.canv.setLineWidth(2.2)
            self.canv.line(1.1, 0, 1.1, self.height)
            self.inner.drawOn(self.canv, 4 * mm, self.below)

    class Rule(Flowable):
        def __init__(self, color=LINE, weight=0.5, indent=0.0):
            super().__init__()
            self.color, self.weight, self.indent = color, weight, indent

        def wrap(self, avail_width, avail_height):
            self.width, self.height = avail_width, self.weight
            return self.width, self.height

        def draw(self):
            self.canv.setStrokeColor(HexColor(self.color))
            self.canv.setLineWidth(self.weight)
            self.canv.line(self.indent, 0, self.width, 0)

    def pair(name, value) -> list:
        return [Paragraph(name.upper(), label), Paragraph(value, body)]

    def section(name) -> list:
        return [Spacer(1, 7 * mm), Paragraph(name.upper(), style("section", font="strong", size=7.6)),
                Spacer(1, 1 * mm), Rule(INK, 1.2), Spacer(1, 3 * mm)]

    state = ("Complete", "#4f7d5d") if view["complete"] else ("Incomplete", "#9c7a3c")
    summary = Table(
        [[pair("Exported", strong(view["exported"])),
          pair("Completeness", f'<font name="{fonts["strong"]}" color="{state[1]}">{state[0]}</font> '
               f'<font color="{MUTED}">{view["reviewed"]}</font>')],
         [pair("Decision history", f'{strong(view["events"])} <font color="{MUTED}">{view["chain"]}</font>'),
          pair("Written by", strong(view["writer"]))],
         [[Paragraph("HEAD HASH", label), Paragraph(view["head"] or "no events", mono)], ""],
         [[Paragraph("CHECK THIS EXPORT", label), Paragraph(escape(VERIFY), mono)], ""]],
        colWidths=[width / 2, width / 2])
    summary.setStyle(TableStyle([
        ("SPAN", (0, 2), (1, 2)), ("SPAN", (0, 3), (1, 3)),
        ("LINEABOVE", (0, 0), (-1, 0), 1.2, HexColor(INK)),
        ("LINEBELOW", (0, 0), (-1, -2), 0.5, HexColor(LINE)),
        ("LINEBELOW", (0, -1), (-1, -1), 0.5, HexColor(INK)),
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    story = [Paragraph("EVIDENCE CHAIN · AUDIT EXPORT", style("kicker", size=7.2, color=MUTED)),
             Spacer(1, 1.5 * mm),
             Paragraph(text(view["title"]), style("title", font="strong", size=16, lead=20.5)),
             Spacer(1, 5 * mm), summary, *section("Claims and evidence")]

    claim_text = style("claim", size=10.2, lead=14.2)
    quote = style("quote", size=8.5, lead=12, leftIndent=side)
    place = style("place", size=7.3, color=MUTED, leftIndent=side)
    note = style("note", size=8.0, lead=11.2, leftIndent=side)
    source_line = style("source", size=8.8, lead=12.2, leftIndent=side, bulletIndent=0)
    for claim in view["claims"]:
        color = STATUS_COLOR.get(claim["status"], "#808a92")
        title = Table(
            [[Paragraph(f'<font name="{fonts["mono"]}" size="8.4" color="{MUTED}">{claim["number"]}</font>'
                        f'&nbsp;&nbsp;{text(claim["label"])}',
                        style("ctitle", font="strong", size=10.8, lead=14)),
              Paragraph(STATUS.get(claim["status"], claim["status"]).upper(),
                        style("cstatus", font="strong", size=6.8, color=color, alignment=2))]],
            colWidths=[width - 4 * mm - 26 * mm, 26 * mm])
        title.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
                                   ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                   ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                   ("TOPPADDING", (0, 0), (-1, -1), 0),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 1)]))
        story.append(KeepTogether([
            Barred(title, color),
            Barred(Paragraph(f"Claim version {claim['version']} · {text(claim['review'])}", small),
                   color),
            Barred(Paragraph(text(claim["text"]), claim_text), color, above=4, below=6)]))
        for item in claim["evidence"]:
            role = ROLE_COLOR.get(item["role"], "#375a6b")
            story += [
                Barred(Rule(), color),
                KeepTogether([
                    Barred(Paragraph(
                        f'<bullet font="{fonts["strong"]}" size="6.6" color="{role}">'
                        f'{escape(item["role"].upper())}</bullet>'
                        f'{strong(item["source"])} {text(item["cite"])}', source_line), color, above=5),
                    Barred(Paragraph(text(item["place"]), place), color)]),
                Barred(Paragraph(text(item["quote"]), quote), color, above=3, below=3),
                Barred(Paragraph(
                    f'<font size="6.6" color="{MUTED}">NOTE</font>&nbsp;&nbsp;'
                    f'{text(item["note"] or "none")}', note), color, below=6)]
        story.append(Spacer(1, 6 * mm))

    def grid(rows, widths, monos):
        table = Table(
            [[Paragraph(name.upper(), head) for name in rows[0]],
             *([Paragraph(text(value, "mono" if index in monos else "text"),
                          cell_mono if index in monos else cell)
                for index, value in enumerate(row)] for row in rows[1:])],
            colWidths=widths, repeatRows=1, splitInRow=1)   # a long cell runs on to the next page
        table.setStyle(TableStyle([
            ("LINEBELOW", (0, 0), (-1, 0), 0.5, HexColor(INK)),
            ("LINEBELOW", (0, 1), (-1, -1), 0.5, HexColor(LINE)),
            ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5), ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
        return table

    if view["sources"]:
        story += [*section("Sources")[1:], grid(
            [("", "Source", "Identifiers", "File hash", "At export", "Used in"),
             *((source["number"], f"{source['cite']} {source['journal']}".strip(),
                "\n".join(source["identifiers"]), source["hash"], source["status"],
                ", ".join(source["claims"])) for source in view["sources"])],
            [7 * mm, width - 95 * mm, 36 * mm, 23 * mm, 15 * mm, 14 * mm], {0, 2, 3, 5})]
    story += [*section("Decision history"), grid(
        [("Time (UTC)", "Decision", "Claim", "By", "Hash"),
         *((row["time"], row["decision"] + (f" · {row['detail']}" if row["detail"] else ""),
            row["claim"], f"{row['actor']} · {row['role']}", row["hash"])
           for row in view["history"])],
        [32 * mm, width - 112 * mm, 12 * mm, 46 * mm, 22 * mm], {0, 2, 4}),
        Spacer(1, 6 * mm), Paragraph(CLOSING, small)]

    footer_font, head_hash = fonts["text"], view["head"][:12]

    class Numbered(canvas.Canvas):
        """Draws the footer when the document is saved, so it can say 'of y'."""

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.pages = []

        def showPage(self):
            self.pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            for index, page in enumerate(self.pages, 1):
                self.__dict__.update(page)
                self.setFillColor(HexColor(MUTED))
                self.setFont(footer_font, 7)
                self.drawString(16 * mm, 10 * mm, "evidence-chain.pdf")
                self.drawRightString(A4[0] - 16 * mm, 10 * mm, f"Page {index} of {len(self.pages)}")
                self.setFont(fonts["mono"], 7)
                self.drawCentredString(A4[0] / 2, 10 * mm, f"head {head_hash}" if head_hash else "")
                super().showPage()
            super().save()

    output = io.BytesIO()
    # A page frame pads its content by 6 points, so the margins are that much smaller.
    SimpleDocTemplate(output, pagesize=A4, leftMargin=16 * mm - 6, rightMargin=16 * mm - 6,
                      topMargin=17 * mm - 6, bottomMargin=19 * mm - 6,
                      title=f"Evidence Chain: {view['title']}").build(story, canvasmaker=Numbered)
    return output.getvalue()
