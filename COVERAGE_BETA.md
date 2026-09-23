# Evidica — Open Coverage search contract

Introduced in v1.1.1; current as of v1.2.4. This layer adds local federated
search while preserving every earlier Manuscript, PDF, citation, archive, and
triage reference.

## Provider roles

- PubMed, OpenAlex, and Europe PMC are first-class search providers.
- Crossref is enrichment-only. It may fill blank fields on DOI-bearing records;
  it does not replace confirmed or higher-priority metadata.
- Queries are provider-native. A copied query is an unverified draft until a
  reviewer validates it for that provider.
- OpenAlex plain text uses its `search` parameter. Advanced plans may use an
  explicit `search=...&filter=...` form; only `search`, `filter`, and `sort`
  are accepted, so credentials and pagination controls cannot be injected by
  a saved query.
- A failed provider is recorded as failed. It is never reported as zero results,
  and successful providers in the same run remain usable (`partial`).

## Stable identity and deduplication

The existing `papers.pmid` column is retained as the stable local `paper_id` so
old PDF paths, passage indexes, Manuscript citations, and evidence snapshots do
not need destructive re-keying. External PMID, DOI, PMCID, OpenAlex, and
provider-native IDs are stored separately.

Automatic collapse is conservative:

1. exact PMID;
2. exact normalized DOI;
3. exact provider-native identifier.

Title-only and title/author/year similarities enter the dedup review queue. A
reviewer chooses **Same paper** (attach the hit and identifiers to an existing
paper) or **Different paper** (create a new local paper and suppress that pair
in future runs). Conflicting exact identifiers never trigger an unsafe merge.
Every occurrence of a pending/conflicting record remains linked to its own
search run, even when the provider returns it again before a human decision.
Preprints, final publications, corrections, and retractions remain distinct
when their DOIs differ.

## Screen responsibility

- Overview shows deduplicated project progress only.
- Search shows configured native queries, current provider progress, and the
  pageable, reopenable run ledger.
- Settings → Search Providers contains activation, write-only credentials, and
  the last explicit connection-check status only. Checks make lightweight,
  read-only provider requests and persist no result counts or record payloads.
- Library shows one canonical row with compact source badges and links built
  from stored identifiers rather than guessed ID formats.
- Search History export is the PRISMA audit source for provider raw counts,
  collapsed duplicates, conflicts, pending review, and unique records.

## Audit fields

Each search run preserves its native query, provider/API version, time, status,
latency, error, raw hit payload, original rank, resolved paper ID, and aggregate
counts (`raw_hits`, `unique_papers`, `collapsed_duplicates`, `pending_review`,
`conflicts`, `new`, and `existing`). It also derives cross-provider `overlap`
as the number of linked canonical papers found by more than one provider in
that run. CSV/Markdown Library exports include the local paper ID, external
identifiers, source list, and run IDs.
