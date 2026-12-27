"""Render a library paper as a reference in common styles.

Best-effort renderings for JOURNAL ARTICLES from the fields we store (authors,
title, journal, year, DOI, PMID). Real citation styles have many edge cases;
treat these as solid drafts to verify, not authoritative output.

    cite(paper_dict, style)  ->  str      # style in STYLES
"""
import re

STYLES = ["mla", "apa", "chicago", "harvard", "bibtex"]
STYLE_LABELS = {"mla": "MLA", "apa": "APA", "chicago": "Chicago",
                "harvard": "Harvard", "bibtex": "BibTeX"}


def _parse_authors(s):
    """'Wang TKM, Griffin BP, et al.' -> ([('Wang','TKM'),('Griffin','BP')], True)."""
    etal, out = False, []
    for p in [x.strip() for x in (s or "").split(",") if x.strip()]:
        if re.fullmatch(r"et\s*al\.?", p, re.I):
            etal = True
            continue
        m = re.match(r"^(.*\S)\s+([A-Za-z][A-Za-z.]*)$", p)   # 'Surname INITIALS'
        if m:
            out.append((m.group(1).strip(), re.sub(r"[^A-Za-z]", "", m.group(2)).upper()))
        else:
            out.append((p, ""))
    return out, etal


def _dot(ini, sep=" "):
    return sep.join(f"{c}." for c in ini)


def _last_fm(l, i):                      # 'Wang, T. K. M.'
    return f"{l}, {_dot(i)}" if i else l


def _fm_last(l, i):                      # 'T. K. M. Wang'
    return f"{_dot(i)} {l}".strip()


def _join(names, last_sep):
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + last_sep + names[-1]


def _title_dot(p):                       # title with a single trailing period
    t = (p.get("title") or "").strip()
    return (t.rstrip(".") + ".") if t else ""


def _year(p):
    return str(p["year"]) if p.get("year") else "n.d."


def _dotfix(s):                          # add a terminal period unless one's there
    s = (s or "").strip()
    return s if (not s or s.endswith(".")) else s + "."


# ---- styles ----------------------------------------------------------
def _apa(authors, etal, p):
    names = [_last_fm(l, i) for l, i in authors]
    if etal and names:
        a = ", ".join(names) + ", et al."
    else:
        a = _join(names, ", & ")
        if a and not a.endswith("."):
            a += "."
    out = " ".join(x for x in [a, f"({_year(p)}).", _title_dot(p),
                               (p["journal"] + "." if p.get("journal") else "")] if x)
    if p.get("doi"):
        out += f" https://doi.org/{p['doi']}"
    return out.strip()


def _mla(authors, etal, p):
    names = [_last_fm(l, i) for l, i in authors]
    if etal or len(names) >= 3:
        a = (names[0] + ", et al.") if names else ""
    elif len(names) == 2:
        a = _dotfix(f"{names[0]}, and {_fm_last(*authors[1])}")
    else:
        a = _dotfix(names[0]) if names else ""
    title = f'"{_title_dot(p)}"' if p.get("title") else ""
    jy = ", ".join(x for x in [p.get("journal", ""), _year(p)] if x)
    return " ".join(x for x in [a, title, (jy + "." if jy else "")] if x).strip()


def _chicago(authors, etal, p):
    if authors:
        names = [_last_fm(*authors[0])] + [_fm_last(l, i) for l, i in authors[1:]]
        a = _join(names, ", and ") + ("," if etal else "")
        if etal:
            a += " et al"
        a = _dotfix(a.rstrip(","))
    else:
        a = ""
    title = f'"{_title_dot(p)}"' if p.get("title") else ""
    jy = f"{p.get('journal','')} ({_year(p)})." if p.get("journal") else f"({_year(p)})."
    return " ".join(x for x in [a, title, jy] if x).strip()


def _harvard(authors, etal, p):
    names = [f"{l}, {_dot(i, '')}" if i else l for l, i in authors]   # Wang, T.K.M.
    a = _join(names, " and ")
    if etal and names:
        a += " et al."
    head = ", ".join(x for x in [a, _year(p)] if x)
    out = " ".join(x for x in [head + "." if head else "", _title_dot(p),
                               (p["journal"] + "." if p.get("journal") else "")] if x)
    return out.strip()


def _bibtex(authors, etal, p):
    key = (authors[0][0].lower() if authors else "ref")
    key = re.sub(r"[^a-z0-9]", "", key) + (str(p["year"]) if p.get("year") else "")
    auth = " and ".join(_last_fm(l, i) for l, i in authors) or "Unknown"
    if etal:
        auth += " and others"
    fields = [("author", auth), ("title", (p.get("title") or "").strip().rstrip(".")),
              ("journal", p.get("journal") or ""), ("year", p.get("year")),
              ("doi", p.get("doi") or "")]
    body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields if v)
    return f"@article{{{key or 'ref'},\n{body}\n}}"


_FN = {"apa": _apa, "mla": _mla, "chicago": _chicago,
       "harvard": _harvard, "bibtex": _bibtex}


def cite(paper, style="apa"):
    style = style if style in _FN else "apa"
    authors, etal = _parse_authors(paper.get("authors"))
    return _FN[style](authors, etal, paper)
