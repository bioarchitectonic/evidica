"""Statistics-method detector and reference cards. Pure, offline, deterministic.

Design invariants (context §2): NO LLM, NO inference, NO network. Detection is
plain word-boundary string matching of a curated knowledge base against a
paper's title + abstract (the only text Evidica stores; context §3). Nothing
here writes to the DB. The web layer calls `detect` at read time.

Public API:
    detect(title, abstract) -> [method_id, ...]   # in KB order, de-duplicated
    card(method_id)         -> dict | None         # one reference card
    all_cards()             -> [dict, ...]          # the whole KB, KB order
"""
import json
import re
from pathlib import Path

_KB_PATH = Path(__file__).parent / "stats_methods.json"


def _alias_pattern(alias: str) -> str:
    """Regex for one alias. Alphanumeric edges get a boundary so short tokens
    don't match inside other words (e.g. `NNT` never fires inside `announced`);
    symbol edges (`I²`, `τ²`) skip the boundary, since `\\b` misbehaves next to
    non-ASCII/superscript characters (context §6)."""
    a = alias.strip()
    lead = r"(?<![A-Za-z0-9])" if a[:1].isascii() and a[:1].isalnum() else ""
    tail = r"(?![A-Za-z0-9])" if a[-1:].isascii() and a[-1:].isalnum() else ""
    return lead + re.escape(a) + tail


def _load():
    data = json.loads(_KB_PATH.read_text(encoding="utf-8"))
    by_id, matchers = {}, []
    for m in data:
        by_id[m["id"]] = m
        # one alternation regex per method (fast: one search per method per paper)
        pattern = "|".join(_alias_pattern(a) for a in m["aliases"])
        matchers.append((re.compile(pattern, re.IGNORECASE), m["id"]))
    order = {m["id"]: i for i, m in enumerate(data)}
    return data, by_id, matchers, order


_ALL, _BY_ID, _MATCHERS, _ORDER = _load()


def _norm(s: str) -> str:
    # normalise curly apostrophes so "Cochran's Q" still matches "Cochran’s Q"
    return (s or "").replace("’", "'")


def detect(title: str = "", abstract: str = "") -> list[str]:
    """Return the ids of methods whose aliases appear in title + abstract,
    in stable KB order. Empty list when nothing matches."""
    text = _norm(f"{title}\n{abstract}")
    if not text.strip():
        return []
    hits = {mid for rx, mid in _MATCHERS if rx.search(text)}
    return sorted(hits, key=_ORDER.get)


def card(method_id: str) -> dict | None:
    """One reference card by id, or None for an unknown id."""
    return _BY_ID.get(method_id)


def all_cards() -> list[dict]:
    """The whole knowledge base, in KB order (a copy, so callers can't mutate it)."""
    return [dict(m) for m in _ALL]


if __name__ == "__main__":
    # ponytail: self-check, the runnable guard for the matching logic.
    ex = ("We ran a random-effects meta-analysis (DerSimonian-Laird). "
          "Heterogeneity was high (I2 = 78%, Cochran's Q p<0.01, tau-squared "
          "reported). Egger's test suggested funnel plot asymmetry. Pooled "
          "odds ratio 1.4; a Cox proportional hazards model gave the HR.")
    got = detect("Hedges' g and GRADE certainty", ex)
    assert "random-effects" in got and "dersimonian-laird" in got
    assert "i2" in got and "cochran-q" in got and "tau2" in got
    assert "eggers-test" in got and "funnel-plot" in got
    assert "odds-ratio" in got and "cox-ph" in got
    assert "hedges-g" in got and "grade" in got
    # word-boundary safety: a bare letter must NOT summon a method
    assert detect("", "the value of r and d and g were noted") == []
    # unknown id -> None; every card round-trips
    assert card("nope") is None
    assert all(card(m["id"]) for m in all_cards())
    assert detect("", "") == []
    print(f"stats.py self-check OK: {len(_ALL)} methods, "
          f"{sum(len(m['aliases']) for m in _ALL)} aliases")
