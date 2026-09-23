"""Helpers for the v3 identity layer without breaking the legacy PMID key.

``papers.pmid`` remains the stable local primary key because PDF, evidence and
Manuscript records already refer to it. New code calls that value ``paper_id``
and obtains real external identifiers from ``paper_identifiers``.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any


_SCHEME_ALIASES = {
    "pmid": "pmid",
    "doi": "doi",
    "pmcid": "pmcid",
    "openalex": "openalex",
    "openalex_id": "openalex",
    "europepmc": "europepmc",
    "europepmc_id": "europepmc",
}


def paper_id(row: dict) -> str:
    """Return the stable local identifier from either v2 or v3 row shapes."""
    return str(row.get("paper_id") or row.get("pmid") or "").strip()


def _add(out: dict[str, str], scheme: Any, value: Any) -> None:
    key = _SCHEME_ALIASES.get(str(scheme or "").strip().lower())
    if not key or value is None:
        return
    if isinstance(value, (list, tuple, set)):
        for item in value:
            _add(out, key, item)
        return
    text = str(value).strip()
    if text and key not in out:
        out[key] = text


def coerce_identifiers(value: Any) -> dict[str, str]:
    """Normalize dict/list database and API identifier payloads to one map."""
    out: dict[str, str] = {}
    if isinstance(value, dict):
        for scheme, item in value.items():
            if isinstance(item, dict):
                _add(out, scheme, item.get("normalized_value") or item.get("value"))
            else:
                _add(out, scheme, item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            if isinstance(item, dict):
                _add(out, item.get("scheme") or item.get("identifier_type"),
                     item.get("normalized_value") or item.get("value"))
    return out


def identifiers_for(db, row: dict) -> dict[str, str]:
    """Read external IDs from an enriched row or the v3 identifier table.

    The numeric-primary-key fallback is deliberately limited to digits, which
    keeps old v2 PMID libraries functional without treating OpenAlex IDs or
    generated ``evd_`` keys as PubMed identifiers.
    """
    out = coerce_identifiers(row.get("identifiers"))
    key = paper_id(row)
    if key and hasattr(db, "identifiers_for"):
        try:
            stored = db.identifiers_for(key)
        except Exception:
            stored = None
        out = {**coerce_identifiers(stored), **out}
    _add(out, "doi", row.get("doi"))
    if "pmid" not in out and re.fullmatch(r"\d{1,9}", key):
        out["pmid"] = key
    return out


def pdf_file_key(value: str) -> str:
    """Filesystem-safe, stable key that never embeds DOI slashes or URLs."""
    value = str(value or "").strip()
    if re.fullmatch(r"\d{1,9}", value):
        return value
    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:24]

