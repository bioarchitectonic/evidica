# Evidica — Evidence Chain contract

Introduced in v1.2.0; current as of v1.2.4.

Evidence Chain is a claim-centric provenance layer for the existing plain-text
Manuscript editor. It does not generate claims or judge scientific truth. It
preserves the relationship between a human-written claim, the exact source
passages chosen by a human, the managed manuscript citation, and the human
review history.

## Durable graph

```text
Evidence Group
  └─ accepted claim version (immutable)
      ├─ saved BM25 passage search run
      ├─ evidence link + human role/note
      │   └─ frozen passage/paper/discovery snapshot (immutable)
      ├─ managed multi-source citation cluster
      └─ hash-linked human decision events (append-only)
```

The canonical chain lives in `evidica_manuscripts.db` (schema version 2), not in
the rebuildable `evidica_index.db` or resettable Library. Existing
`manuscripts`, `manuscript_references`, `citation_evidence`, and
`manuscript_sources` rows are not re-keyed or deleted.

New tables:

- `evidence_groups` — current anchor, citation, review, and archive state.
- `evidence_group_versions` — immutable accepted claim text and anchor context.
- `passage_search_runs` — persisted `bm25-v1` query and ranked result contract.
- `evidence_snapshots` — immutable passage, PDF SHA-256, paper, identifier, and
  compact discovery provenance.
- `evidence_links` — group membership, human evidence role, note, soft removal.
- `evidence_events` — append-only, per-Manuscript SHA-256 hash chain.

Opening a pre-v1.2 Manuscript database creates a SQLite backup under
`evidica_work/backups/` before the additive migration. Legacy
`citation_evidence` remains visible as **Unassigned Evidence**; Evidica never
infers a claim relationship from an old citation.

## Anchor and citation rules

A group can only be created from an explicit 8–2,000 character selection. It
stores the exact text/hash, offsets, 80-character prefix/suffix, Manuscript
revision, and body hash.

After a Manuscript save:

1. The exact claim at the stored offset remains anchored.
2. If it moved and occurs exactly once, its current offset is relocated.
3. No occurrence becomes `anchor_status=missing`.
4. Multiple occurrences become `anchor_status=ambiguous`.
5. Missing/ambiguous claims become `Needs review`; no fuzzy or semantic
   re-anchoring is attempted.

A human resolves drift by selecting the new claim and choosing **Update to
selection**, which creates a new immutable claim version.

Evidence attachment and citation insertion are one SQLite transaction. The
server validates that the passage came from a persisted search result for the
current claim version, freezes it, registers the reference, and edits the
Manuscript body. Multiple passages from one paper yield one citation token;
multiple papers form one managed cluster. A cluster is automatically replaced
only when its exact server-managed text remains at the claim-relative anchor.
Manual edits produce `Citation sync needed` and are never overwritten. A human
must select the edited citation and choose **Repair citation**.

## Human review

Evidence roles are:

- Direct support
- Background
- Methodological support
- Contrasting evidence
- Limitation
- Definition
- Unclassified

`Reviewed` requires an anchored claim, a normal managed citation, at least one
evidence link, no `Unclassified` links, and current source-file hashes. Claim,
role/note, evidence, source bytes, citation, or claim-version changes invalidate
or block review.

Settings stores a local actor name plus one role (`Author`, `Coauthor`,
`Reviewer`, `Curator`). This is an audit label only; v1.2 adds no login,
identity verification, team authorization, or cloud synchronization.

Each meaningful action stores canonical event JSON and:

```text
event_hash = SHA256(previous_event_hash + canonical_event_json)
```

SQLite triggers reject event UPDATE/DELETE. The verifier recomputes the chain.
This is **tamper-evident**, not tamper-proof: a privileged person with database
access could replace the database or rewrite triggers and hashes.

Events are read back in the order of their recorded times. From 1.2.6, each
event is recorded with a time later than the event before it: if the system
clock repeats a value or steps back, or if two requests overlap and the one
that read the clock first writes second, the event is given the next possible
time after the previous event instead of the clock reading. Earlier versions
recorded the clock reading as it was, so in those cases two events could be
read back out of order and the chain failed verification.

From 1.2.6, the event that records an attachment (`evidence_added`) also holds
the passage as it was frozen: `quote_sha256`, the SHA-256 of the quote as
UTF-8, `page`, and `document_sha256`, the hash of the source file. The head
hash then covers them. An event written by an earlier version holds none of
the three, and events are never changed.

## Public API

- `GET/POST /api/manuscript/evidence-groups`
- `GET/PATCH /api/manuscript/evidence-groups/{group_id}`
- `POST /api/manuscript/evidence-groups/{group_id}/reanchor`
- `POST /api/manuscript/evidence-groups/{group_id}/search`
- `POST /api/manuscript/evidence-groups/{group_id}/evidence`
- `PATCH/DELETE /api/manuscript/evidence-groups/{group_id}/evidence/{link_id}`
- `POST /api/manuscript/evidence-groups/{group_id}/citation/repair`
- `POST /api/manuscript/evidence-groups/{group_id}/review`
- `GET /api/manuscript/evidence-chain/verify`
- `GET /api/manuscript/evidence-chain/export`

Every mutating request includes the expected Manuscript `revision`. A stale
revision returns HTTP 409 with the current draft. Claim drift, source drift,
stale passage-search results, and manual citation edits also return HTTP 409
instead of silently guessing or overwriting.

`export` defaults to a ZIP and also accepts `format=json|markdown|pdf`. The ZIP
contains:

- `evidence-chain.json`
- `evidence-chain.md`
- `evidence-chain.pdf`
- `evidence-chain.html` (from 1.2.6)
- `manifest.sha256`

From 1.2.6, `evidence-chain.json` also carries:

- `generator`: the name and version of the program that wrote the export.
- `search_runs`: one entry per evidence search, with `id`, `group_id`,
  `version_number`, `query`, `algorithm`, `result_limit`, `actor_name`,
  `actor_role` and `created_at`. An evidence item names its search in
  `passage_search_run_id`. The passages a search returned are not exported.
- `events[].event_json`: the exact text that was hashed for the event.
  `events[].event` is the same content, parsed, as before. A reader can
  recompute the chain from `event_json` and does not have to serialise `event`
  again.

The format name stays `evidica-evidence-chain-v1`, because these changes only
add fields. An export from an earlier version has none of the three.

The PDF and the Markdown report show the same content in the same order: a
summary (export time, completeness, number of events, the version that wrote
the export, the head hash and the command that checks the export), the claims
with their evidence, the sources, and the decision history with times and hash
prefixes. The PDF is set in bundled Inter, IBM Plex Mono and Noto Sans KR, all
under SIL OFL 1.1. A character the Latin font lacks, Korean for one, is set in
Noto Sans KR.

`evidence-chain.html` is the same report as one web page. It opens from the
file with no network request and no other file, and its claims fold. The page
carries the record as JSON and checks that copy when it is opened: the event
chain, the audit block, and the claims, the evidence and the reviews against
what the chain holds. The check is the file
`src/evidica/assets/evidence_chain_verify.js`, which the tests run with Node on
the test vectors. A page can be changed together with its own check, so the
page says what it checked and points to `evidica verify` for the export.

Exports include claims, statuses, exact quotes, roles, notes, actor labels,
pages/citations, compact search/dedup provenance, and event history. They
exclude provider raw payloads, source PDFs, page images, API credentials, and
secrets. Draft or warning-state exports are allowed but marked
`verification_status: incomplete`. An archived claim is listed and does not
count: an export is complete when it has a claim that is not archived and
every such claim is reviewed.

## Verifying an export

`evidica verify <export>` checks an export from its files alone. It takes the
ZIP, or the folder the ZIP was unpacked to. It opens no database and creates no
work folder, so it also runs on a computer that has never held the project.

```bash
evidica verify evidence-chain_20261227_1530.zip
```

It makes six checks:

1. `files`: each file listed in `manifest.sha256` has the SHA-256 listed there.
2. `chain`: each event hash is recomputed from the previous hash and the
   event's `event_json`, and the fields shown next to an event are the ones
   that were hashed. An export from 1.2.5 or earlier has no `event_json`. Its
   events are serialised again from their parsed form, and the output says so.
3. `audit`: the last hash and the number of events are `audit.head_hash` and
   `audit.event_count`.
4. `claims`: every claim the chain created is in the export, and no other.
   Each `claim.claim_hash` is the SHA-256 of its `claim.claim_text` and is the
   hash that the claim's last `group_created` or `group_reanchored` event
   holds. A claim is archived in the export when the chain says so.
5. `evidence`: the evidence items of each claim, and their roles, are the ones
   the chain holds: every `evidence_added`, less every `evidence_removed`, with
   the role of the last event that set it. For an item attached with 1.2.6 or
   later, the SHA-256 of its quote, its page and its file hash are the ones its
   `evidence_added` event holds. The line of this check says for how many of
   the items that was compared.
6. `reviews`: for each claim shown as reviewed, the `review_basis_hash` is
   recomputed from the claim hash, the citation text and the evidence links,
   and a review with that hash still stands in the chain. A review stands
   until the next decision on its claim other than a new label. An export that
   calls itself `complete` in `verification_status` has to show at least one
   claim that is not archived, and every such claim as reviewed.

The exit code is 0 when every check holds and 1 otherwise. `--json` prints the
result for another program. A file that is not an export, a damaged archive
included, gives `NOT verified` and exit code 1. So does an archive that holds
a name other than a plain file name, two names that differ only in the case of
their letters or in a dot at the end, or an entry that is named differently in
the list of the archive and at its data: after unpacking, the file that was
checked might not be the one that is read. These rules do not catch every archive that another
program unpacks differently, so after unpacking an archive, run
`evidica verify` on the folder. The output for an archive says so.

What a passing result means:

- The export agrees with itself: its files, its event chain, its claims, its
  evidence and its reviews fit together.
- The hashes are not keyed, so someone who changes an export can compute them
  again. To know that the record is the one you made, compare the head hash
  that `verify` prints with one you recorded somewhere else, for example in the
  manuscript. Checks 4 to 6 tie the record to the chain, so a matching head
  hash covers the events, which claims there are and their texts, which
  evidence each claim has and in which role, the quote, the page and the file
  hash of evidence attached with 1.2.6 or later, and for each reviewed claim
  its citation text and the notes and document hashes of its evidence.
- These comparisons read `evidence-chain.json`, and a matching head hash
  covers nothing else in that file. Among what it does not cover: the paper
  details of an evidence item, labels, the manuscript text, the notes and the
  citation text of a claim that is not reviewed, the search records, and the
  quote, the page and the file hash of evidence attached before 1.2.6 (a
  review covers the file hash for its claim).
- It does not cover the three reports either. The Markdown file, the PDF and
  the web page are checked against `manifest.sha256` only, and that file can
  be written again. The output of `verify` says so.
- The chain holds decisions. When a source file changes, or a claim sentence
  or its citation is edited in the manuscript, the app asks for a new review
  and writes no event. The chain then still holds the earlier review, so a
  matching head hash does not show that a review has lapsed in this way.
- The source PDFs are not in an export, so whether a quote is in its source is
  not checked.

## From an export to an Evidence Manifest

`evidica manifest <export> --with <file> --out <folder>` projects an export to
an Evidence Manifest in the 0.2 draft. A manifest is a record for other people:
it holds the claims, where each piece of evidence is in its source, and the
decisions behind them. It holds no manuscript and no source text.

```bash
evidica manifest evidence-chain_20261227_1530.zip --with project.json --out manifest/
```

The export is the only source of recorded facts, and no database is read. What
an export does not hold comes from the file given with `--with`, a JSON file in
the manifest's own shape:

```json
{
  "license": "CC-BY-4.0",
  "project": {
    "id": "my-review-2026",
    "research_question": "What the review asks.",
    "contributors": [
      {"label": "A. Researcher", "role": "Investigation", "recorded_as": ["A. Researcher"]}
    ]
  },
  "computational_assistance": {
    "evidence_decisions": {"generative_ai": false},
    "claim_drafting": {"generative_ai": false},
    "statement": "No generative model was used for any content in this record."
  }
}
```

- `label` is the public name of a contributor. `recorded_as` lists the actor
  names the export holds for that person. They are replaced by the label and
  are not written to the manifest.
- The two `generative_ai` values and the statement are the researcher's own
  declaration. The command never fills them in.
- `search_strategy` and `screening` can be given in the same file. When they
  are not, the manifest names them under `not_provided`.

The command writes `evidence-manifest.json`, `evidence-manifest.md` and
`manifest.sha256` into the folder. It writes nothing when:

- the export does not pass `evidica verify`;
- the file leaves out a required statement, or an actor name has no label;
- an evidence item is `Unclassified`, a source has no persistent identifier,
  or a text looks like a file path or an email address;
- the folder already holds a manifest.

Evidence notes are left out unless `--include-notes` is given, and each note
that is left out is listed under `redactions`. Quotes are never written: an
evidence item carries the SHA-256 of its passage and the place of the passage.

The command publishes nothing. Read the three files before you release them.

## Explicit v1.2 boundaries

- Plain `<textarea>` editor remains; no rich-text editor migration.
- Local BM25 remains; no embeddings, LLM role assignment, or entailment score.
- One `main` Manuscript is exposed in the UI; schema/API remain Manuscript-scoped.
- No team auth, remote sync, truth score, automatic evidence-quality judgment,
  or provider ranking fusion.
