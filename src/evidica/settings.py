"""Persisted user settings, so a new person can configure Evidica without code.

Stored as JSON in the work dir. Environment variables still override the file
(handy for the CLI / power users), but the app's Settings screen is the easy
path for anyone who does not want to touch code.
"""
import json
import os
import threading

from .config import WORK_DIR

SETTINGS_PATH = WORK_DIR / "evidica_settings.json"

DEFAULTS = {
    "contact_email": "",                              # required by NCBI + Unpaywall
    "ncbi_api_key": "",                               # optional, raises rate limit
    "openalex_api_key": "",                           # required for OpenAlex search
    "obsidian_vault": "",                             # blank = Obsidian not configured (optional)
    "builder_name": "",                               # shown on the About card
    "dedication": "",                                 # optional note shown on the About card
    "evidence_actor_name": "",                        # local audit label; no login/auth
    "evidence_actor_role": "Author",                  # Author/Coauthor/Reviewer/Curator
    "search_streams": [],                              # user-editable review streams
    "search_engine": "pubmed",                        # legacy single-provider preference
    "search_provider_enabled": {                      # connector availability, not run history
        "pubmed": True,
        "openalex": False,
        "europepmc": True,
        "crossref": True,
    },
    # Last explicit connection probe only. Never store credentials, counts,
    # queries, provider payloads, or search history in this settings field.
    "search_provider_health": {},
}

_ENV = {"contact_email": "EVIDICA_EMAIL",
        "ncbi_api_key": "NCBI_API_KEY",
        "openalex_api_key": "OPENALEX_API_KEY",
        "obsidian_vault": "EVIDICA_OBSIDIAN"}

SECRET_KEYS = frozenset({"ncbi_api_key", "openalex_api_key"})
PROVIDER_IDS = ("pubmed", "openalex", "europepmc", "crossref")
PROVIDER_HEALTH_STATUSES = frozenset({"ok", "error", "needs_setup"})
_SETTINGS_LOCK = threading.RLock()


def _read_file() -> dict:
    with _SETTINGS_LOCK:
        if SETTINGS_PATH.exists():
            try:
                # v1.1 may have created this file with the process umask. Seal
                # an upgraded key-bearing file before parsing or returning it.
                try:
                    os.chmod(SETTINGS_PATH, 0o600)
                except OSError:
                    # Non-POSIX filesystems may not expose mode bits.
                    pass
                value = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
                return value if isinstance(value, dict) else {}
            except Exception:
                return {}
        return {}


def _write_file(values: dict) -> None:
    """Atomically replace the settings file while concurrent probes finish."""
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp_path = SETTINGS_PATH.with_name(
        f".{SETTINGS_PATH.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        temp_path.write_text(json.dumps(values, indent=2), encoding="utf-8")
        try:
            os.chmod(temp_path, 0o600)
        except OSError:
            # Some filesystems do not expose POSIX modes. Atomic replacement
            # and the write-only API contract still apply there.
            pass
        os.replace(temp_path, SETTINGS_PATH)
    finally:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass


def effective() -> dict:
    """File values, with environment variables winning where set."""
    d = {**DEFAULTS, **_read_file()}
    for key, env in _ENV.items():
        if os.environ.get(env):
            d[key] = os.environ[env]
    d["search_streams"] = normalize_streams(d.get("search_streams"))
    d["search_provider_enabled"] = normalize_provider_enabled(
        d.get("search_provider_enabled"))
    d["search_provider_health"] = normalize_provider_health(
        d.get("search_provider_health"))
    d["evidence_actor_name"] = str(d.get("evidence_actor_name") or "").strip()[:200]
    role = str(d.get("evidence_actor_role") or "Author").strip()
    d["evidence_actor_role"] = (
        role if role in {"Author", "Coauthor", "Reviewer", "Curator"}
        else "Author")
    return d


def save(updates: dict) -> dict:
    updates = dict(updates or {})
    with _SETTINGS_LOCK:
        cur = _read_file()
        if "search_streams" in updates:
            updates["search_streams"] = normalize_streams(updates["search_streams"])
        if "search_provider_enabled" in updates:
            previous = normalize_provider_enabled(cur.get("search_provider_enabled"))
            requested = updates["search_provider_enabled"]
            if isinstance(requested, dict):
                previous.update({str(k).lower(): bool(v)
                                 for k, v in requested.items()
                                 if str(k).lower() in PROVIDER_IDS})
            updates["search_provider_enabled"] = normalize_provider_enabled(previous)
        if "search_provider_health" in updates:
            updates["search_provider_health"] = normalize_provider_health(
                updates["search_provider_health"])

        # A changed credential/contact invalidates the old probe result. The
        # next explicit check will establish health for the new configuration.
        health = normalize_provider_health(cur.get("search_provider_health"))
        if "ncbi_api_key" in updates:
            health.pop("pubmed", None)
        if "openalex_api_key" in updates:
            health.pop("openalex", None)
        if "contact_email" in updates:
            health.pop("pubmed", None)
            health.pop("crossref", None)
        if not updates.get("search_provider_health"):
            cur["search_provider_health"] = health

        cur.update({k: v for k, v in updates.items() if k in DEFAULTS})
        _write_file(cur)
    return effective()


def normalize_streams(value) -> list[dict]:
    """Return usable stream definitions while preserving user order."""
    streams = value if isinstance(value, list) else []
    out, seen = [], set()
    for item in streams:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("id", "")).strip().lower()
        sid = "".join(ch for ch in sid if ch.isalnum() or ch in ("_", "-"))
        if not sid or sid in seen:
            continue
        label = str(item.get("label") or sid).strip()
        color = str(item.get("color") or "#7f8a95").strip()
        if not re_color(color):
            color = "#7f8a95"
        out.append({"id": sid, "label": label, "color": color})
        seen.add(sid)
    return out


def normalize_provider_enabled(value) -> dict[str, bool]:
    """Return a complete, known-provider activation map."""
    defaults = DEFAULTS["search_provider_enabled"]
    supplied = value if isinstance(value, dict) else {}
    return {provider: bool(supplied.get(provider, defaults[provider]))
            for provider in PROVIDER_IDS}


def normalize_provider_health(value) -> dict[str, dict]:
    """Keep only non-secret, bounded connection-check metadata."""
    supplied = value if isinstance(value, dict) else {}
    normalized: dict[str, dict] = {}
    for raw_provider, raw_record in supplied.items():
        provider = str(raw_provider).strip().lower()
        if provider not in PROVIDER_IDS or not isinstance(raw_record, dict):
            continue
        status = str(raw_record.get("status") or "").strip().lower()
        if status not in PROVIDER_HEALTH_STATUSES:
            continue
        try:
            checked_at = float(raw_record.get("checked_at"))
        except (TypeError, ValueError):
            continue
        if checked_at <= 0:
            continue
        error = str(raw_record.get("error") or "").strip() or None
        error_code = str(raw_record.get("error_code") or "").strip() or None
        normalized[provider] = {
            "checked_at": checked_at,
            "status": status,
            "error": error[:500] if error else None,
            "error_code": error_code[:80] if error_code else None,
        }
    return normalized


def provider_health() -> dict[str, dict]:
    """Return persisted, non-secret health checks keyed by provider ID."""
    return normalize_provider_health(effective().get("search_provider_health"))


def record_provider_health(provider: str, record: dict) -> dict:
    """Persist one probe without losing checks completing on other threads."""
    provider = str(provider or "").strip().lower()
    if provider not in PROVIDER_IDS:
        raise ValueError(f"Unknown provider: {provider!r}")
    with _SETTINGS_LOCK:
        cur = _read_file()
        health = normalize_provider_health(cur.get("search_provider_health"))
        candidate = normalize_provider_health({provider: record})
        if provider not in candidate:
            raise ValueError("Invalid provider health record.")
        health[provider] = candidate[provider]
        cur["search_provider_health"] = health
        _write_file(cur)
        return dict(candidate[provider])


def public() -> dict:
    """Settings payload safe to return to the browser.

    API keys are write-only: callers can see whether a key is configured, but
    never receive the secret itself. Environment-provided keys follow the same
    rule.
    """
    values = effective()
    for key in SECRET_KEYS:
        values[f"{key}_configured"] = bool(values.get(key))
        values.pop(key, None)
    values["email_set"] = bool(values.get("contact_email"))
    return values


def re_color(value: str) -> bool:
    if len(value) != 7 or not value.startswith("#"):
        return False
    return all(ch in "0123456789abcdefABCDEF" for ch in value[1:])


# convenience getters used by the stages at call time (always live)
def email() -> str:
    return effective()["contact_email"] or "evidica-user@example.com"


def ncbi_key():
    return effective()["ncbi_api_key"] or None


def openalex_key():
    return effective()["openalex_api_key"] or None


def provider_enabled(provider: str) -> bool:
    return effective()["search_provider_enabled"].get(provider, False)


def vault() -> str:
    return effective()["obsidian_vault"]


def streams() -> list[dict]:
    return effective()["search_streams"]


def stream_ids() -> list[str]:
    return [s["id"] for s in streams()]
