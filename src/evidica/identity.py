"""Canonical identifier and conservative duplicate-candidate helpers.

The legacy ``papers.pmid`` column remains the canonical local paper key even
when it contains an OpenAlex id.  This module deliberately separates that
local key from externally assigned identifiers.

Only exact external identifiers resolve papers automatically.  Title/author/
year comparisons are deterministic and may *suggest* a duplicate, but never
merge one.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import hashlib
import json
import re
import unicodedata
from urllib.parse import unquote


_SCHEME_ALIASES = {
    "pubmed": "pmid",
    "pubmed_id": "pmid",
    "pmid": "pmid",
    "doi": "doi",
    "pmc": "pmcid",
    "pmcid": "pmcid",
    "openalex": "openalex",
    "openalex_id": "openalex",
    "europe_pmc": "europepmc",
    "europepmc": "europepmc",
    "europepmc_id": "europepmc",
}
_PRIORITY = {"pmid": 0, "doi": 1, "pmcid": 2}
_DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$", re.IGNORECASE)


@dataclass(frozen=True)
class NormalizedIdentifier:
    scheme: str
    value: str
    raw_value: str


@dataclass(frozen=True)
class IdentityResolution:
    """Result of looking up a set of exact identifiers.

    ``paper_id`` is populated only when every matched identifier agrees.
    Conflicting matches are returned in ``conflicting_paper_ids`` and must be
    sent to review instead of being merged automatically.
    """

    paper_id: str | None
    matched_scheme: str | None = None
    matched_value: str | None = None
    conflicting_paper_ids: tuple[str, ...] = ()

    @property
    def is_conflict(self) -> bool:
        return bool(self.conflicting_paper_ids)


def canonical_scheme(scheme: str, *, provider: str | None = None) -> str:
    raw = str(scheme or "").strip().lower().replace("-", "_")
    if raw in {"provider", "provider_id", "native", "native_id"}:
        provider_name = str(provider or "").strip().lower()
        if not provider_name:
            raise ValueError("provider is required for a provider-native identifier")
        return f"provider:{provider_name}"
    if raw.startswith("provider:"):
        provider_name = raw.split(":", 1)[1].strip()
        if not provider_name:
            raise ValueError("provider-native identifier scheme is incomplete")
        return f"provider:{provider_name}"
    return _SCHEME_ALIASES.get(raw, raw)


def normalize_identifier(
    scheme: str,
    value: object,
    *,
    provider: str | None = None,
) -> NormalizedIdentifier | None:
    """Normalize one exact identifier without guessing its type."""

    if value is None:
        return None
    raw_value = str(value).strip()
    if not raw_value:
        return None
    normalized_scheme = canonical_scheme(scheme, provider=provider)

    if normalized_scheme == "pmid":
        cleaned = re.sub(
            r"^https?://(?:www\.)?pubmed\.ncbi\.nlm\.nih\.gov/",
            "",
            raw_value,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(r"^pmid\s*:\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = cleaned.strip().strip("/")
        if not cleaned.isdigit():
            return None
        # PubMed identifiers are numeric.  Canonicalizing leading zeros avoids
        # treating URL/text variants as different ids.
        normalized_value = str(int(cleaned))
    elif normalized_scheme == "doi":
        cleaned = unquote(raw_value).strip()
        cleaned = re.sub(r"^doi\s*:\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(
            r"^https?://(?:(?:dx|www)\.)?doi\.org/",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = cleaned.strip().strip("<>{}[]")
        # Periods and commas commonly trail a DOI in prose and are not part of
        # the identifier.  Parentheses are retained because they can be valid.
        cleaned = cleaned.rstrip(".,;").lower()
        if not _DOI_RE.match(cleaned):
            return None
        normalized_value = cleaned
    elif normalized_scheme == "pmcid":
        cleaned = re.sub(
            r"^https?://(?:(?:www\.)?ncbi\.nlm\.nih\.gov/pmc/articles|pmc\.ncbi\.nlm\.nih\.gov/articles)/",
            "",
            raw_value,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(r"^pmcid\s*:\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = cleaned.strip().strip("/")
        match = re.fullmatch(r"(?:PMC)?(\d+)", cleaned, flags=re.IGNORECASE)
        if not match:
            return None
        normalized_value = f"PMC{int(match.group(1))}"
    elif normalized_scheme == "openalex":
        cleaned = re.sub(
            r"^https?://(?:www\.)?openalex\.org/",
            "",
            raw_value,
            flags=re.IGNORECASE,
        ).strip().strip("/")
        match = re.fullmatch(r"W(\d+)", cleaned, flags=re.IGNORECASE)
        if not match:
            return None
        normalized_value = f"W{int(match.group(1))}"
    else:
        # Provider-native ids are exact opaque strings.  Do not case-fold or
        # otherwise reinterpret them.
        normalized_value = raw_value

    return NormalizedIdentifier(
        scheme=normalized_scheme,
        value=normalized_value,
        raw_value=raw_value,
    )


def normalize_identifiers(
    identifiers: Mapping[str, object] | Iterable[object] | None,
    *,
    provider: str | None = None,
) -> list[NormalizedIdentifier]:
    """Coerce mapping/list identifier shapes into a unique ordered list.

    Accepted iterable items are ``NormalizedIdentifier``, ``(scheme, value)``,
    or mappings with ``scheme``/``value`` keys.
    """

    if not identifiers:
        return []
    if isinstance(identifiers, Mapping):
        if "scheme" in identifiers and (
            "value" in identifiers or "normalized_value" in identifiers
        ):
            items: Iterable[object] = [identifiers]
        else:
            expanded: list[object] = []
            for scheme, value in identifiers.items():
                values = (
                    value
                    if isinstance(value, (list, tuple, set))
                    else [value]
                )
                for member in values:
                    if isinstance(member, Mapping):
                        expanded.append({"scheme": scheme, **dict(member)})
                    else:
                        expanded.append((scheme, member))
            items = expanded
    else:
        items = identifiers

    normalized: dict[tuple[str, str], NormalizedIdentifier] = {}
    for item in items:
        item_provider = provider
        if isinstance(item, NormalizedIdentifier):
            identifier = item
        elif isinstance(item, Mapping):
            item_provider = item.get("provider") or provider
            identifier = normalize_identifier(
                str(item.get("scheme") or ""),
                item.get("value") or item.get("normalized_value"),
                provider=str(item_provider) if item_provider else None,
            )
        else:
            try:
                scheme, value = item  # type: ignore[misc]
            except (TypeError, ValueError):
                raise ValueError("identifier items must contain scheme and value")
            identifier = normalize_identifier(
                str(scheme), value, provider=item_provider
            )
        if identifier is not None:
            normalized[(identifier.scheme, identifier.value)] = identifier

    return sorted(
        normalized.values(),
        key=lambda item: (
            _PRIORITY.get(item.scheme, 3),
            item.scheme,
            item.value,
        ),
    )


def normalize_title(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value or "")).casefold()
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(re.findall(r"[^\W_]+", text, flags=re.UNICODE))


def first_author_surname(value: object) -> str:
    """Extract a stable first-author surname from common flattened forms."""

    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    first = str(value or "").split(",", 1)[0].strip()
    tokens = re.findall(r"[^\W_]+", normalize_title(first), flags=re.UNICODE)
    if not tokens:
        return ""
    if len(tokens) == 1:
        return tokens[0]
    # Evidica's PubMed form is "Surname Initials"; OpenAlex commonly emits
    # "Given Surname".  A short alphabetic final token is treated as initials.
    final = tokens[-1]
    if len(final) <= 3:
        return tokens[0]
    return final


def duplicate_reason(candidate: Mapping[str, object], existing: Mapping[str, object]) -> str | None:
    """Return a deterministic review reason, never an auto-merge decision."""

    candidate_title = normalize_title(candidate.get("title"))
    existing_title = normalize_title(existing.get("title"))
    if not candidate_title or not existing_title:
        return None
    if candidate_title == existing_title:
        return "title_exact"

    candidate_tokens = candidate_title.split()
    existing_tokens = existing_title.split()
    if min(len(candidate_tokens), len(existing_tokens)) < 8:
        return None
    candidate_set, existing_set = set(candidate_tokens), set(existing_tokens)
    overlap = len(candidate_set & existing_set) / max(
        len(candidate_set), len(existing_set)
    )
    if overlap < 0.90:
        return None

    candidate_author = first_author_surname(
        candidate.get("first_author") or candidate.get("authors")
    )
    existing_author = first_author_surname(
        existing.get("first_author") or existing.get("authors")
    )
    if not candidate_author or candidate_author != existing_author:
        return None
    try:
        candidate_year = int(candidate.get("year"))  # type: ignore[arg-type]
        existing_year = int(existing.get("year"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if abs(candidate_year - existing_year) > 1:
        return None
    return "title_author_year"


def candidate_fingerprint(
    candidate: Mapping[str, object],
    *,
    provider: str | None = None,
    provider_record_id: str | None = None,
) -> str:
    """Stable key used to remember negative duplicate decisions."""

    provider_name = str(provider or "").strip().lower()
    native_id = str(provider_record_id or "").strip()
    if provider_name and native_id:
        basis = {
            "provider": provider_name,
            "provider_record_id": native_id,
        }
    else:
        identifier_values = [
        (item.scheme, item.value)
        for item in normalize_identifiers(
            candidate.get("identifiers")  # type: ignore[arg-type]
            if isinstance(candidate, Mapping)
            else None,
            provider=provider,
        )
        ]
        basis = {
            "provider": provider_name,
            "provider_record_id": native_id,
            "title": normalize_title(candidate.get("title")),
            "first_author": first_author_surname(
                candidate.get("first_author") or candidate.get("authors")
            ),
            "year": candidate.get("year"),
            "identifiers": identifier_values,
        }
    encoded = json.dumps(
        basis, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
