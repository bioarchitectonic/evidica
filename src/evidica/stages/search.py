"""Federated search orchestration and the compatibility single-provider facade.

Provider adapters only speak to their APIs and normalize records. This stage
owns the product rules: persisted native queries, limited parallel execution,
exact identity resolution, conservative duplicate review, metadata precedence,
run audit, and non-blocking Crossref enrichment.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import csv
import io
import json
import threading
import time
from typing import Callable, Iterable, Mapping

from .base import Stage
from .. import settings
from ..models import Paper
from ..search import (
    CrossrefEnricher,
    NormalizedCandidate,
    OpenAlexProvider,
    ProviderError,
    ProviderResponseError,
    ProviderRegistry,
    PubMedProvider,
    UnknownProviderError,
    build_default_registry,
)


SEARCH_PROVIDER_IDS = ("pubmed", "openalex", "europepmc")
# Identity commits use evidence-rich identifiers first.  Keep this separate
# from the provider/UI order so Europe PMC can establish a PMID key before an
# overlapping DOI-only OpenAlex hit when PubMed is not part of the run.
INGEST_PROVIDER_PRIORITY = ("pubmed", "europepmc", "openalex")
ENRICHMENT_PROVIDER_IDS = ("crossref",)
ENGINES = SEARCH_PROVIDER_IDS
_GLOBAL_CANDIDATE_INGEST_LOCK = threading.RLock()


class SearchMaintenanceConflict(RuntimeError):
    """A clear/restore and scholarly API writes must never overlap."""

    code = "library_maintenance_conflict"


def _json_object(value) -> dict:
    if isinstance(value, dict):
        return dict(value)
    try:
        decoded = json.loads(value or "{}")
        return decoded if isinstance(decoded, dict) else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def _blank(value) -> bool:
    return value is None or value == "" or value == [] or value == ()


class SearchStage(Stage):
    name = "search"

    def __init__(
        self,
        db,
        *,
        registry_factory: Callable[[], ProviderRegistry] | None = None,
        crossref_factory: Callable[[], CrossrefEnricher] | None = None,
    ):
        super().__init__(db)
        self._registry_factory = registry_factory
        self._crossref_factory = crossref_factory
        # One coordination lock makes maintenance admission atomic with queued
        # run registration and Crossref worker registration. Maintenance uses
        # a nonblocking acquire so destructive actions reject instead of wait.
        self._coordination_lock = threading.RLock()
        self._maintenance_active = False
        self._active_runs: set[str] = set()
        self._enrichment_inflight: set[tuple[str, str]] = set()
        self._enrichment_attempted: set[tuple[str, str]] = set()
        self._enrichment_slots = threading.BoundedSemaphore(2)
        self._provider_check_locks = {
            provider: threading.Lock()
            for provider in (*SEARCH_PROVIDER_IDS, *ENRICHMENT_PROVIDER_IDS)
        }

    # ---- destructive Library maintenance --------------------------
    @contextmanager
    def library_maintenance(self):
        """Exclusively admit one clear/restore operation without waiting."""
        acquired = self._coordination_lock.acquire(blocking=False)
        if not acquired:
            raise SearchMaintenanceConflict(
                "Search activity is being registered; try again shortly.")
        try:
            if (self._maintenance_active or self._active_runs
                    or self._enrichment_inflight):
                raise SearchMaintenanceConflict(
                    "Library maintenance is unavailable while search or "
                    "metadata enrichment is active.")
            self._maintenance_active = True
        finally:
            self._coordination_lock.release()
        try:
            yield
        finally:
            with self._coordination_lock:
                self._maintenance_active = False

    def _ensure_search_start_allowed(self) -> None:
        if self._maintenance_active:
            raise SearchMaintenanceConflict(
                "A Library clear or restore is in progress.")

    def _create_registered_run(self, **kwargs) -> dict:
        """Create a queued ledger row and register it in one critical section."""
        with self._coordination_lock:
            self._ensure_search_start_allowed()
            created = self.db.create_search_run(**kwargs)
            self._active_runs.add(created["id"])
            return created

    def _launch_registered_run(self, run_id: str, *, background: bool) -> None:
        try:
            if background:
                threading.Thread(
                    target=self._execute_guarded, args=(run_id,),
                    name=f"evidica-search-{run_id[-8:]}", daemon=True,
                ).start()
            else:
                self._execute_guarded(run_id)
        except Exception:
            with self._coordination_lock:
                self._active_runs.discard(run_id)
            try:
                self.db.finish_search_run(
                    run_id, status="failed", error="Search worker could not start.")
            except Exception:
                pass
            raise

    # ---- providers --------------------------------------------------
    def registry(self) -> ProviderRegistry:
        if self._registry_factory:
            return self._registry_factory()
        configured = settings.effective()
        return build_default_registry(
            email=configured.get("contact_email") or "",
            ncbi_api_key=configured.get("ncbi_api_key") or None,
            openalex_api_key=configured.get("openalex_api_key") or None,
        )

    def crossref(self) -> CrossrefEnricher:
        if self._crossref_factory:
            return self._crossref_factory()
        return CrossrefEnricher(email=settings.effective().get("contact_email") or "")

    def providers(self) -> list[dict]:
        configured = settings.effective().get("search_provider_enabled") or {}
        checked_providers = settings.provider_health()
        descriptors = self.registry().descriptors()
        descriptors.append(self.crossref().descriptor().to_dict())
        output = []
        for descriptor in descriptors:
            provider_id = descriptor["id"]
            ready = bool(descriptor.get("ready"))
            enabled = bool(configured.get(provider_id, False))
            check = checked_providers.get(provider_id) or {}
            check_status = check.get("status")
            if not enabled:
                health = "disabled"
            elif not ready:
                health = "needs_setup"
            elif check_status == "ok":
                health = "available"
            elif check_status in {"error", "needs_setup"}:
                health = ("needs_setup" if check_status == "needs_setup"
                          else "unavailable")
            else:
                health = "not_checked"
            output.append({
                **descriptor,
                "label": descriptor.get("display_name") or provider_id,
                "role": ("enrichment" if descriptor.get("capabilities", {})
                         .get("enrichment_only") else "search"),
                "enabled": enabled,
                "credential_ready": ready,
                "health": health,
                "last_check": check.get("checked_at"),
                "last_check_status": check_status,
                "last_check_error": check.get("error"),
                "last_check_error_code": check.get("error_code"),
            })
        return output

    def check_provider(self, provider_id: str) -> dict:
        provider_id = str(provider_id or "").strip().lower()
        if provider_id not in (*SEARCH_PROVIDER_IDS, *ENRICHMENT_PROVIDER_IDS):
            raise UnknownProviderError(provider_id, f"Unknown provider: {provider_id!r}")
        with self._provider_check_locks[provider_id]:
            provider = (self.crossref() if provider_id == "crossref"
                        else self.registry().get(provider_id))
            try:
                provider.probe()
                record = {
                    "checked_at": time.time(),
                    "status": "ok",
                    "error": None,
                    "error_code": None,
                }
            except ProviderError as exc:
                record = {
                    "checked_at": time.time(),
                    "status": ("needs_setup" if exc.code == "not_configured"
                               else "error"),
                    "error": self._safe_probe_error(exc),
                    "error_code": exc.code,
                }
            except Exception:
                # Never persist raw exceptions: request errors may contain a
                # credential-bearing URL.
                record = {
                    "checked_at": time.time(),
                    "status": "error",
                    "error": "Connection check failed unexpectedly.",
                    "error_code": "unexpected_error",
                }
            settings.record_provider_health(provider_id, record)
        return next(p for p in self.providers() if p["id"] == provider_id)

    @staticmethod
    def _safe_probe_error(exc: ProviderError) -> str:
        """Return a useful persisted message without echoing request URLs."""
        if exc.code == "not_configured":
            return "Required provider credentials are not configured."
        if exc.code == "rate_limited":
            return "Provider rate limit reached; try the check again later."
        if exc.code == "transport_error":
            return "Could not connect to the provider."
        if exc.code == "invalid_response":
            return "Provider returned an unexpected response."
        if exc.code == "http_error":
            suffix = f" (HTTP {exc.status_code})" if exc.status_code else ""
            return f"Provider rejected the connection check{suffix}."
        return "Provider connection check failed."

    # ---- native-query plans ----------------------------------------
    @staticmethod
    def _plan_payload(plan: dict | None, *, stream: str | None = None) -> dict:
        if not plan:
            return {"plan_id": None, "stream": stream, "name": None, "plans": []}
        return {
            **plan,
            "plan_id": plan.get("id"),
            "plans": [
                {**query, "limit": query.get("result_limit")}
                for query in plan.get("queries", [])
            ],
        }

    def get_plan(self, *, stream: str | None = None,
                 plan_id: str | None = None) -> dict:
        plan = self.db.get_search_plan(plan_id=plan_id, stream=stream)
        if plan:
            return self._plan_payload(plan)
        enabled = settings.effective().get("search_provider_enabled") or {}
        return {
            "plan_id": None,
            "stream": stream,
            "name": None,
            "plans": [
                {"provider": provider, "query": "",
                 "enabled": bool(enabled.get(provider, False)),
                 "limit": 300, "result_limit": 300,
                 "draft_unverified": False}
                for provider in SEARCH_PROVIDER_IDS
            ],
        }

    def save_plan(self, plans: Iterable[Mapping], *, stream: str | None = None,
                  plan_id: str | None = None, name: str | None = None) -> dict:
        normalized = []
        for item in plans:
            provider = str(item.get("provider") or "").strip().lower()
            if provider not in SEARCH_PROVIDER_IDS:
                raise UnknownProviderError(provider, f"Unknown search provider: {provider!r}")
            normalized.append({
                "provider": provider,
                "query": str(item.get("query") or ""),
                "enabled": bool(item.get("enabled", True)),
                "result_limit": int(item.get("result_limit", item.get("limit", 300))),
                "draft_unverified": bool(item.get(
                    "draft_unverified", item.get("unverified", False))),
            })
        plan = self.db.save_search_plan(
            plan_id=plan_id, stream=stream, name=name, queries=normalized)
        return self._plan_payload(plan)

    # ---- run lifecycle ---------------------------------------------
    def start_run(self, *, stream: str | None = None,
                  plan_id: str | None = None,
                  providers: Iterable[str] | None = None,
                  background: bool = True) -> dict:
        # Hold admission from the first plan read through queued-run creation.
        # An ongoing clear/restore is rejected before any access to its DB, and
        # a competing maintenance request sees the registered queued run.
        with self._coordination_lock:
            self._ensure_search_start_allowed()
            plan = self.db.get_search_plan(plan_id=plan_id, stream=stream)
            if plan is None and plan_id is None and stream is not None:
                # v1.1 had one global search configuration. Reuse it for an
                # older workspace until a stream-specific native plan is saved.
                plan = self.db.get_search_plan(stream=None)
            if plan is None:
                raise ValueError(
                    "Save at least one provider query before running searches.")
            selected = {
                str(p).strip().lower() for p in providers or () if str(p).strip()
            }
            unknown = selected - set(SEARCH_PROVIDER_IDS)
            if unknown:
                provider = sorted(unknown)[0]
                raise UnknownProviderError(
                    provider, f"Unknown search provider: {provider!r}")
            connector_enabled = (
                settings.effective().get("search_provider_enabled") or {})
            queries = [
                query for query in plan.get("queries", [])
                if query.get("enabled")
                and (not selected or query["provider"] in selected)
                and connector_enabled.get(query["provider"], False)
            ]
            if not queries:
                raise ValueError(
                    "No enabled, configured provider query is available to run.")
            created = self._create_registered_run(
                plan_id=plan["id"],
                stream=stream if stream is not None else plan.get("stream"),
                provider_queries=queries,
            )
        run_id = created["id"]
        self._launch_registered_run(run_id, background=background)
        return self.get_run(run_id)

    def _execute_guarded(self, run_id: str) -> None:
        try:
            self.execute_run(run_id)
        except Exception as exc:
            run = self.db.get_search_run(run_id) or {}
            for provider in run.get("providers", []):
                if provider.get("status") in {"queued", "running"}:
                    try:
                        self.db.finish_provider_run(
                            run_id, provider["provider"], status="failed",
                            error=f"orchestration_error: {exc}")
                    except Exception:
                        pass
            try:
                self.db.finish_search_run(run_id, status="failed", error=str(exc))
            except Exception:
                pass
        finally:
            with self._coordination_lock:
                self._active_runs.discard(run_id)

    def execute_run(self, run_id: str) -> dict:
        run = self.db.get_search_run(run_id)
        if run is None:
            raise KeyError(f"unknown search run: {run_id}")
        registry = self.registry()
        rows = list(run.get("providers") or [])
        if not rows:
            return self.db.finish_search_run(run_id, status="failed",
                                             error="Search run has no providers")
        self.db.start_search_run(run_id)
        run_new_ids: set[str] = set()
        max_workers = min(3, len(rows))
        with ThreadPoolExecutor(max_workers=max_workers,
                                thread_name_prefix="evidica-provider") as executor:
            futures = {}
            for row in rows:
                provider_id = row["provider"]
                try:
                    provider = registry.get(provider_id)
                    self.db.start_provider_run(
                        run_id, provider_id, query=row.get("query"),
                        requested_limit=row.get("requested_limit"),
                        api_version=provider.api_version)
                    future = executor.submit(
                        provider.search, row.get("query") or "",
                        limit=int(row.get("requested_limit") or 300))
                    futures[provider_id] = (future, row.get("query") or "")
                except Exception as exc:
                    self._finish_provider_error(run_id, provider_id, exc)

            # Consume results in identity priority rather than completion
            # order.  Each safe higher-priority batch is committed and marked
            # complete immediately; later providers may still be in flight.
            for provider_id in INGEST_PROVIDER_PRIORITY:
                if provider_id not in futures:
                    continue
                future, query = futures[provider_id]
                try:
                    batch = future.result()
                    batch_provider = str(batch.provider or "").strip().lower()
                    candidate_providers = {
                        str(candidate.provider or "").strip().lower()
                        for candidate in batch.candidates
                    }
                    if (batch_provider != provider_id
                            or candidate_providers - {provider_id}):
                        raise ProviderResponseError(
                            provider_id,
                            "Provider response identity does not match the "
                            f"scheduled connector ({batch_provider or 'blank'}).")
                    for candidate in batch.candidates:
                        # resolve -> possible review -> create -> identifier
                        # registration is one in-process critical section, so
                        # two simultaneous runs cannot create duplicate evd rows.
                        with _GLOBAL_CANDIDATE_INGEST_LOCK:
                            self._process_candidate(run_id, candidate, query,
                                                    run_new_ids)
                    self.db.finish_provider_run(
                        run_id, provider_id, status="completed",
                        total_available=batch.total,
                        fetched_count=len(batch.candidates),
                        raw_hits=len(batch.candidates),
                        api_version=batch.api_version,
                        request_count=batch.request_count,
                        rate_limit=(batch.rate_limit.to_dict()
                                    if batch.rate_limit else None))
                except Exception as exc:
                    self._finish_provider_error(run_id, provider_id, exc)
        finished = self.db.finish_search_run(run_id)
        self.db.log(None, self.name,
                    f"run {run_id} -> {finished['status']} "
                    f"({finished['raw_hits']} raw, {finished['unique_papers']} unique)")
        return finished

    def _finish_provider_error(self, run_id: str, provider: str, exc: Exception) -> None:
        if isinstance(exc, ProviderError):
            message = f"{exc.code}: {exc.message}"
        else:
            message = f"unexpected_error: {exc}"
        try:
            self.db.finish_provider_run(run_id, provider, status="failed", error=message)
        except KeyError:
            self.db.start_provider_run(run_id, provider)
            self.db.finish_provider_run(run_id, provider, status="failed", error=message)

    @staticmethod
    def _candidate_payload(candidate: NormalizedCandidate) -> dict:
        value = candidate.to_paper_mapping()
        value.update({
            "provider": candidate.provider,
            "provider_record_id": candidate.provider_record_id,
            "rank": candidate.rank,
        })
        return value

    def _process_candidate(self, run_id: str, candidate: NormalizedCandidate,
                           query: str, run_new_ids: set[str]) -> None:
        payload = self._candidate_payload(candidate)
        payload["run_id"] = run_id
        payload["query"] = query
        exact_ids = dict(candidate.identifiers)
        exact_ids["provider"] = candidate.provider_record_id
        resolution = self.db.resolve_identity(exact_ids, provider=candidate.provider)
        hit_id = self.db.record_search_hit(
            run_id, candidate.provider, candidate.provider_record_id,
            original_rank=candidate.rank, candidate=payload,
            raw_payload=dict(candidate.raw), dedup_status="unresolved")

        if resolution.is_conflict:
            self.db.record_identity_conflict(
                payload, resolution.conflicting_paper_ids,
                search_hit_id=hit_id, provider=candidate.provider,
                provider_record_id=candidate.provider_record_id)
            return

        if resolution.paper_id:
            paper_id = resolution.paper_id
            self._apply_candidate_metadata(paper_id, payload, candidate.provider, query)
            self.db.register_identifiers(paper_id, exact_ids, provider=candidate.provider)
            is_new = paper_id in run_new_ids
            library_status = "new" if is_new else "existing"
            self.db.link_search_hit(hit_id, paper_id, dedup_status="exact",
                                    library_status=library_status)
            self._schedule_enrichment(paper_id, candidate.doi, is_new=is_new)
            return

        # Only globally identifier-poor records enter fuzzy review. Preserve the
        # native ID separately so a Same/Different decision becomes exact later.
        global_schemes = {"pmid", "doi", "pmcid", "openalex"}
        if not (set(candidate.identifiers) & global_schemes):
            review_payload = {**payload,
                              "all_identifiers": dict(candidate.identifiers),
                              "identifiers": {}}
            suggestions = self.db.suggest_duplicates(
                review_payload, search_hit_id=hit_id, provider=candidate.provider,
                provider_record_id=candidate.provider_record_id)
            if any(item.get("status") in {"pending", "conflict"}
                   for item in suggestions):
                return

        preferred_id = candidate.pmid
        paper_id = self._create_candidate_paper(
            payload, provider=candidate.provider, query=query,
            paper_id=preferred_id)
        run_new_ids.add(paper_id)
        outcomes = self.db.register_identifiers(
            paper_id, exact_ids, provider=candidate.provider)
        conflicts = [item["conflict_paper_id"] for item in outcomes
                     if item.get("conflict_paper_id")]
        if conflicts:
            self.db.record_identity_conflict(
                payload, conflicts, search_hit_id=hit_id,
                provider=candidate.provider,
                provider_record_id=candidate.provider_record_id)
            return
        self.db.link_search_hit(hit_id, paper_id, dedup_status="unique",
                                library_status="new")
        self._schedule_enrichment(paper_id, candidate.doi, is_new=True)

    def _create_candidate_paper(self, payload: Mapping, *, provider: str,
                                query: str, paper_id: str | None = None) -> str:
        paper_id = paper_id or self.db.new_paper_id()
        raw = {"source": provider,
               "providers": [provider], "queries": [query] if query else [],
               "identifiers": dict(payload.get("identifiers") or {})}
        self.db.upsert_paper(Paper(
            pmid=paper_id,
            stream=(self.db.get_search_run(payload.get("run_id", "")) or {}).get("stream"),
            raw=raw))
        self.db.upsert_candidate_metadata(paper_id, payload, provider=provider)
        return paper_id

    def _apply_candidate_metadata(self, paper_id: str, payload: Mapping,
                                  provider: str, query: str = "") -> None:
        self.db.upsert_candidate_metadata(paper_id, payload, provider=provider)
        current = self.db.get(paper_id)
        if current is None:
            raise KeyError(f"unknown paper_id: {paper_id}")
        raw = _json_object(current.get("raw"))
        providers = set(raw.get("providers") or [])
        if raw.get("source"):
            providers.add(str(raw["source"]))
        providers.add(provider)
        queries = set(raw.get("queries") or self.db.queries_for(paper_id))
        if query:
            queries.add(query)
        raw.update({"providers": sorted(providers), "queries": sorted(queries)})
        self.db.update(paper_id, raw=raw)

    # ---- Crossref enrichment ---------------------------------------
    def _schedule_enrichment(self, paper_id: str, doi: str | None, *,
                             is_new: bool = False) -> None:
        enabled = settings.effective().get("search_provider_enabled") or {}
        if not doi or not enabled.get("crossref", False):
            return
        current = self.db.get(paper_id) or {}
        enrichable_fields = ("title", "authors", "journal", "year", "abstract")
        if not is_new and not any(_blank(current.get(field))
                                  for field in enrichable_fields):
            # Crossref is a gap-filler, not a routine refresh that spends an
            # API call on already-complete existing records.
            return
        key = (paper_id, str(doi).strip().lower())
        with self._coordination_lock:
            if self._maintenance_active or key in self._enrichment_attempted:
                return
            self._enrichment_attempted.add(key)
            self._enrichment_inflight.add(key)

        def worker():
            try:
                with self._enrichment_slots:
                    self._enrich_now(paper_id, doi)
            finally:
                with self._coordination_lock:
                    self._enrichment_inflight.discard(key)

        try:
            threading.Thread(
                target=worker, name=f"evidica-crossref-{paper_id[-8:]}",
                daemon=True,
            ).start()
        except Exception:
            with self._coordination_lock:
                self._enrichment_inflight.discard(key)
                self._enrichment_attempted.discard(key)
            raise

    def _enrich_now(self, paper_id: str, doi: str):
        result = self.crossref().enrich(doi)
        applied = []
        if result.ok:
            current = self.db.get(paper_id) or {}
            fill = result.fill_missing(current)
            merged = self.db.upsert_candidate_metadata(
                paper_id,
                {**fill, "identifiers": {"doi": result.doi or doi}},
                provider="crossref")
            applied = merged["updated_fields"]
        self.db.record_enrichment_snapshot(
            paper_id, "crossref", result.to_dict(), external_id=result.doi or doi,
            applied_fields=applied)
        return result

    # ---- dedup review ----------------------------------------------
    def dedup_candidates(self, *, status: str | None = "pending",
                         limit: int = 500) -> list[dict]:
        records = self.db.list_dedup_candidates(status=status, limit=limit)
        output = []
        for record in records:
            existing = self.db.get(record["existing_paper_id"], enrich=True) or {}
            output.append({
                **record,
                "candidate_id": record.get("id"),
                "existing": {key: existing.get(key) for key in (
                    "paper_id", "pmid", "external_pmid", "title", "authors",
                    "journal", "year", "doi", "identifiers", "sources")},
            })
        return output

    def resolve_dedup(self, candidate_id: str, decision: str, *,
                      resolved_paper_id: str | None = None,
                      decided_by: str | None = None,
                      note: str | None = None) -> dict:
        # A browser retry or two simultaneous review actions must not create
        # multiple papers for the same candidate.  This is the same single-
        # process integrity boundary used by search candidate ingestion.
        with _GLOBAL_CANDIDATE_INGEST_LOCK:
            return self._resolve_dedup_locked(
                candidate_id, decision,
                resolved_paper_id=resolved_paper_id,
                decided_by=decided_by, note=note)

    def _resolve_dedup_locked(self, candidate_id: str, decision: str, *,
                              resolved_paper_id: str | None = None,
                              decided_by: str | None = None,
                              note: str | None = None) -> dict:
        record = self.db.get_dedup_candidate(candidate_id)
        if record is None:
            raise KeyError(f"unknown dedup candidate: {candidate_id}")
        if record.get("status") == "conflict":
            raise ValueError(
                "Conflicting exact identifiers cannot be resolved as a fuzzy "
                "same/different decision; correct the identifiers first.")
        if decision not in {"same", "different"}:
            raise ValueError("decision must be same or different")
        if record.get("status") in {"same", "different"}:
            if record["status"] != decision:
                raise ValueError("dedup candidate has already been decided")
            if (resolved_paper_id and record.get("resolved_paper_id")
                    and resolved_paper_id != record["resolved_paper_id"]):
                raise ValueError("dedup candidate is already linked to another paper")
            return record
        payload = dict(record.get("candidate") or {})
        provider = str(payload.get("provider") or "").strip().lower()
        identifiers = dict(payload.get("all_identifiers")
                           or payload.get("identifiers") or {})
        if provider and payload.get("provider_record_id"):
            identifiers["provider"] = payload["provider_record_id"]
        if identifiers:
            exact = self.db.resolve_identity(
                identifiers, provider=provider or None)
            if exact.is_conflict:
                raise ValueError(
                    "Candidate identifiers now conflict with multiple Library papers")
            if exact.paper_id:
                intended = (resolved_paper_id or record["existing_paper_id"]
                            if decision == "same" else None)
                if exact.paper_id != intended:
                    raise ValueError(
                        "Candidate identifiers were linked while this review was pending; "
                        "refresh the duplicate queue")
        if decision == "same":
            target = resolved_paper_id or record["existing_paper_id"]
            self._apply_candidate_metadata(
                target, payload, provider or "local",
                query=str(payload.get("query") or ""))
            if identifiers:
                self.db.register_identifiers(target, identifiers,
                                             provider=provider or None)
        elif decision == "different":
            target = self._create_candidate_paper(
                payload, provider=provider or "local",
                query=str(payload.get("query") or ""))
            if identifiers:
                self.db.register_identifiers(target, identifiers,
                                             provider=provider or None)
        return self.db.resolve_dedup_candidate(
            candidate_id, decision, resolved_paper_id=target,
            decided_by=decided_by, note=note)

    # ---- API payloads / export -------------------------------------
    @staticmethod
    def _run_payload(run: dict) -> dict:
        counts = {
            "raw_hits": int(run.get("raw_hits") or 0),
            "unique_papers": int(run.get("unique_papers") or 0),
            "overlap": int(run.get("overlap_papers") or 0),
            "collapsed_duplicates": int(run.get("collapsed_duplicates") or 0),
            "pending_review": int(run.get("pending_review") or 0),
            "conflicts": int(run.get("conflicts") or 0),
            "new": int(run.get("new_papers") or 0),
            "existing": int(run.get("existing_papers") or 0),
        }
        providers = [{**item, "id": item.get("provider"),
                      "limit": item.get("requested_limit")}
                     for item in run.get("providers", [])]
        return {**run, "run_id": run.get("id"), "counts": counts,
                "providers": providers,
                "plans": [{"provider": p.get("provider"),
                           "query": p.get("query"),
                           "limit": p.get("requested_limit")}
                          for p in providers]}

    def get_run(self, run_id: str, *, include_hits: bool = False) -> dict:
        run = self.db.get_search_run(run_id, include_hits=include_hits)
        if run is None:
            raise KeyError(f"unknown search run: {run_id}")
        return self._run_payload(run)

    def list_runs(
        self,
        *,
        limit: int = 20,
        stream: str | None = None,
        offset: int = 0,
    ) -> list[dict]:
        return [self._run_payload(run) for run in
                self.db.list_search_runs(
                    limit=limit, stream=stream, offset=offset)]

    def export_run(self, run_id: str) -> dict:
        return self.db.export_search_run(run_id)

    def export_run_csv(self, run_id: str) -> str:
        ledger = self.db.export_search_run(run_id)
        run = ledger["run"]
        fields = ["run_id", "provider", "query", "status", "api_version",
                  "created_at", "started_at", "finished_at", "latency_ms",
                  "request_count", "rate_limit",
                  "raw_hits", "unique_papers", "overlap",
                  "collapsed_duplicates",
                  "pending_review", "conflicts", "new", "existing", "error"]
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        for provider in run.get("providers", []):
            writer.writerow({
                "run_id": run["id"], "provider": provider["provider"],
                "query": provider.get("query"), "status": provider.get("status"),
                "api_version": provider.get("api_version"),
                "created_at": provider.get("created_at"),
                "started_at": provider.get("started_at"),
                "finished_at": provider.get("finished_at"),
                "latency_ms": provider.get("latency_ms"),
                "request_count": provider.get("request_count"),
                "rate_limit": json.dumps(provider.get("rate_limit"),
                                         ensure_ascii=False, sort_keys=True)
                              if provider.get("rate_limit") else "",
                "raw_hits": provider.get("raw_hits"),
                "unique_papers": run.get("unique_papers"),
                "overlap": run.get("overlap_papers", 0),
                "collapsed_duplicates": run.get("collapsed_duplicates"),
                "pending_review": run.get("pending_review"),
                "conflicts": run.get("conflicts"),
                "new": run.get("new_papers"),
                "existing": run.get("existing_papers"),
                "error": provider.get("error"),
            })
        return output.getvalue()

    # ---- legacy POST /api/search + v1.1 mapping helpers ------------
    def run(self, *, query: str, stream: str | None = None, retmax: int = 500,
            engine: str = "pubmed") -> dict:
        engine = str(engine or "pubmed").strip().lower()
        if engine not in SEARCH_PROVIDER_IDS:
            raise UnknownProviderError(engine, f"Unknown search provider: {engine!r}")
        # Preserve fixture monkeypatches from v1.1 without using this path in
        # production. A patched instance method is an explicit test seam.
        if "_fetch" in self.__dict__:
            papers = self._fetch(engine, query, stream, retmax)
            added = existing = archived_matches = 0
            for paper in papers:
                current = self.db.get(paper.pmid)
                if current is None:
                    added += 1
                elif current.get("archived_at") is not None:
                    archived_matches += 1
                else:
                    existing += 1
                raw = {**(paper.raw or {}), "source": engine,
                       "queries": sorted(set(self.db.queries_for(paper.pmid)) | {query})}
                paper.raw = raw
                self.db.upsert_paper(paper)
            return {"query": query, "stream": stream, "engine": engine,
                    "found": len(papers), "added": added, "existing": existing,
                    "archived_matches": archived_matches}
        created = self._create_registered_run(
            stream=stream,
            provider_queries=[{"provider": engine, "query": query,
                               "enabled": True, "result_limit": retmax}])
        self._launch_registered_run(created["id"], background=False)
        result = self.get_run(created["id"])
        counts = result["counts"]
        ledger = self.db.export_search_run(created["id"])
        archived_ids = {
            hit.get("paper_id") for hit in ledger["run"].get("hits", [])
            if hit.get("paper_id")
            and (self.db.get(hit["paper_id"]) or {}).get("archived_at") is not None
        }
        archived_matches = len(archived_ids)
        return {"query": query, "stream": stream, "engine": engine,
                "found": counts["raw_hits"], "added": counts["new"],
                "existing": max(0, counts["existing"] - archived_matches),
                "archived_matches": archived_matches,
                "run_id": result["run_id"], "status": result["status"],
                "counts": counts}

    def _fetch(self, engine: str, query: str, stream: str | None,
               retmax: int) -> list[Paper]:
        batch = self.registry().search(engine, query, limit=retmax)
        return [Paper(
            pmid=candidate.pmid or candidate.provider_record_id,
            title=candidate.title, authors=candidate.authors_text,
            journal=candidate.journal, year=candidate.year, doi=candidate.doi,
            abstract=candidate.abstract, stream=stream,
            raw={"source": engine,
                 f"{engine}_id": candidate.provider_record_id})
                for candidate in batch.candidates]

    @staticmethod
    def _abstract_from_inverted(value) -> str:
        return OpenAlexProvider.abstract_from_inverted(value)

    @staticmethod
    def _pmid_from_ids(ids) -> str | None:
        value = (ids or {}).get("pmid") if isinstance(ids, Mapping) else None
        if not value:
            return None
        import re
        match = re.search(r"(\d+)$", str(value).rstrip("/"))
        return match.group(1) if match else None

    @staticmethod
    def _openalex_paper(record: dict, stream) -> Paper | None:
        candidate = OpenAlexProvider.map_record(record, rank=1)
        if candidate is None:
            return None
        return Paper(
            pmid=candidate.pmid or candidate.provider_record_id,
            title=candidate.title, authors=candidate.authors_text,
            journal=candidate.journal, year=candidate.year, doi=candidate.doi,
            abstract=candidate.abstract, stream=stream,
            raw={"source": "openalex", "openalex_id": candidate.openalex_id})

    @staticmethod
    def _parse(xml: str, stream) -> list[Paper]:
        provider = PubMedProvider(email="")
        return [Paper(
            pmid=candidate.pmid or candidate.provider_record_id,
            title=candidate.title, authors=candidate.authors_text,
            journal=candidate.journal, year=candidate.year, doi=candidate.doi,
            abstract=candidate.abstract, stream=stream)
            for candidate in provider.parse_xml(xml)]
