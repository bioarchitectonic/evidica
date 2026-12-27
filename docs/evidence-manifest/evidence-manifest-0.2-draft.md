# Evidica Evidence Manifest, version 0.2 (draft)

License: CC BY 4.0 (this specification and its examples).
Status: draft in the repository. The published version is 0.1. Field names may change before 0.2 is published and again before 1.0.
Author: Jeong-Pyo Han, THE BIO-ARCHITECTONIC.

The changes from 0.1 are listed in section 13. A manifest written to this draft carries `manifest_version` `0.2-draft`.

## 1. Purpose

An Evidence Manifest is a small, self-contained JSON record of how a set of claims in a manuscript is tied to specific passages in specific sources, and of the human decisions that made those ties. It exists so that a reader, reviewer, or repository can assess the foundation of a claim without access to the researcher's private workspace, full-text PDFs, or unfinished notes.

The manifest is produced by the researcher, from a local evidence workflow, at a moment of the researcher's choosing. It is implementation-neutral: Evidica's audit export (`evidica-evidence-chain-v1`) is the first source format, but any tool that records the same decisions can emit a manifest.

What it is not: a citation export, a systematic-review data extraction sheet, a copy of any source text, or a statement that the claims are true. It records provenance and human judgment, not correctness.

## 2. Design rules

1. **Selective openness.** The researcher decides what leaves the machine. The manifest is a projection of the private record, never the record itself.
2. **Decisions are declared, assistance is disclosed.** Every evidence relation carries a role and, optionally, a note, and the manifest says who assigned them. Whether a generative model took part in the evidence decisions or in the wording of the claims is stated by the researcher, separately for each (section 5.3). A tool never fills these statements in, whatever tool wrote the source record.
3. **Locator first, source wording last.** Each evidence item identifies where in the source the passage is (page, section, position) and carries a hash of the passage text. Source wording is left out by default, in every field. A length limit is a rule of this format and not a statement about the right to reproduce a text.
4. **Hashes, not files.** Sources are identified by persistent identifiers and, where the researcher had the file, a SHA-256 of that file. No source files, page images, or provider payloads are included.
5. **Integrity is inherited, not asserted.** The manifest reports the verification result of its source record (event count, head hash). A converter must verify the source record before it writes a manifest and must not report a stronger state than the source has. What a reader can recompute from the manifest alone is stated (section 5.8).
6. **Nothing automatic.** No tool may publish a manifest without the researcher reviewing the exact content that leaves the machine.
7. **Honest completeness.** `complete` describes the review state of the claims in the manifest and nothing else: not the coverage of a literature search and not the validity of a conclusion. If any claim is unreviewed, the manifest says `incomplete`. What is absent is named (sections 5.9 and 5.10).

## 3. Package layout

```text
evidence-manifest.json      the record (this spec)
manifest.sha256             SHA-256 of every other file in the package
evidence-manifest.md        optional, human-readable rendering of the JSON
README.md                   optional, context and license
```

`manifest.sha256` is in `shasum -c` format. The package is a directory or a ZIP; either is acceptable.

## 4. Field classification

Every field carries one of four classes.

| Class | Meaning | Default |
| --- | --- | --- |
| public | safe to release as-is | included |
| optional | useful, released at the researcher's choice | included, removable |
| sensitive | researcher-entered free text or identity; review before release | included only after explicit confirmation |
| prohibited | must never appear in a manifest | rejected by validation |

Prohibited content: manuscript body text, full source text or long excerpts, source files, page images, provider raw payloads, API credentials, contact email, filesystem paths, private notes not attached to an evidence item, any personal data about people other than the listed contributors and the bibliographic authors of the sources.

Every free-text field can carry private or third-party information, a note and a search query included. A pattern check finds file paths and email addresses and nothing more. The researcher reads the text before release.

## 5. Fields

Types: `string`, `int`, `bool`, `iso8601` (UTC, e.g. `2026-09-04T21:29:15Z`), `sha256` (64 lowercase hex), `object`, `array`.

### 5.1 Top level

| Field | Type | Req | Class | Notes / source in evidence-chain-v1 |
| --- | --- | --- | --- | --- |
| `manifest_format` | string | yes | public | constant `evidica-evidence-manifest` |
| `manifest_version` | string | yes | public | `0.2-draft` |
| `generated_at` | iso8601 | yes | public | time of projection, not of the export |
| `generator` | object | yes | public | `{ "name", "version" }` of the tool that wrote the manifest |
| `source_record` | object | yes | public | `{ "format", "exported_at", "generator" }` from `format`, `generated_at` and `generator` of the export. `generator` is null when the export does not name its writer |
| `completeness` | string | yes | public | `complete` or `incomplete`; rule in section 6 |
| `license` | string | yes | public | SPDX identifier for this manifest, e.g. `CC-BY-4.0`; stated by the researcher |
| `project` | object | yes | mixed | section 5.2 |
| `computational_assistance` | object | yes | public | section 5.3 |
| `search_strategy` | array | no | public | section 5.4 |
| `screening` | object | no | public | section 5.5 |
| `sources` | array | yes | public | section 5.6 |
| `claims` | array | yes | mixed | section 5.7 |
| `integrity` | object | yes | public | section 5.8 |
| `redactions` | array | no | public | section 5.9 |
| `not_provided` | array | no | public | section 5.10 |

### 5.2 `project`

| Field | Type | Req | Class | Notes |
| --- | --- | --- | --- | --- |
| `id` | string | yes | public | researcher-chosen stable id (not the local manuscript id) |
| `title` | string | yes | public | from `manuscript.title` unless the researcher overrides |
| `research_question` | string | no | public | stated at projection; a source record does not hold it |
| `contributors` | array | yes | sensitive | each `{ "label": string, "role": string, "orcid": string? }`. `label` is the public name or pseudonym. It replaces the actor name of the source record in every actor field. Roles from CRediT where possible |
| `related_identifiers` | array | no | public | `{ "scheme": string, "value": string, "relation": string }`, e.g. the registration or preprint this manifest supports |

### 5.3 `computational_assistance`

| Field | Type | Req | Class | Notes |
| --- | --- | --- | --- | --- |
| `retrieval` | string | no | public | how passages were found, e.g. `bm25-v1 (local)` from the search runs of the source record |
| `evidence_decisions` | object | yes | public | `{ "generative_ai": bool, "description": string? }`: whether a generative model took part in attaching evidence, assigning roles, writing notes or reviewing |
| `claim_drafting` | object | yes | public | the same shape: whether a generative model took part in wording the claims |
| `other` | array | no | public | further tasks, each `{ "task": string, "generative_ai": bool, "tool": string?, "description": string? }`, e.g. literature search, translation, data extraction |
| `statement` | string | yes | public | the researcher's own sentence on the assistance used |

The three required fields are the researcher's declaration. They follow what journals ask authors to disclose: which task, whether a generative tool was used, and what the author did with its output. A converter must not derive them from the name of the tool that wrote the source record.

### 5.4 `search_strategy[]`

One entry per executed query. A source record for the evidence workflow does not hold the search history of the library, so this block is supplied at projection or named in `not_provided`.

| Field | Type | Req | Class | Notes |
| --- | --- | --- | --- | --- |
| `provider` | string | yes | public | `pubmed`, `europepmc`, `openalex`, `crossref`, ... |
| `query` | string | yes | public | exact string sent |
| `executed_at` | iso8601 | yes | public | |
| `executed_by` | string | yes | public | `evidica` for a search run inside the tool, `external` for an imported ledger |
| `requested_limit` | int | no | public | |
| `total_available` | int | no | public | provider's reported hit count; may be absent |
| `retrieved_count` | int | yes | public | not the same as `total_available` |
| `api_version` | string | no | public | |
| `record_locator` | string | no | optional | where the researcher keeps the full result list (a file name in a repository, not a local path) |

### 5.5 `screening`

Aggregate first; per-record decisions when the tool records them.

| Field | Type | Req | Class | Notes |
| --- | --- | --- | --- | --- |
| `criteria` | string | no | public | inclusion / exclusion text as written by the researcher |
| `decision_vocabulary` | array | yes | public | e.g. `["core", "keep", "maybe", "excluded"]` |
| `counts` | object | yes | public | `{ "retrieved": int, "unique": int, "core": int, ... }` |
| `records` | array | no | public | `{ "source_id": string, "decision": string, "reason": string? }` |

### 5.6 `sources[]`

One entry per source referenced by any evidence item. From `evidence[].paper`, `evidence[].identifiers`, `evidence[].document_sha256`.

| Field | Type | Req | Class | Notes |
| --- | --- | --- | --- | --- |
| `source_id` | string | yes | public | manifest-local id |
| `identifiers` | array | yes | public | `{ "scheme": string, "value": string }`; at least one of `pmid`, `doi`, `pmcid`, `openalex`, `url` |
| `title` | string | yes | public | |
| `authors` | string | no | public | bibliographic attribution, as stored |
| `journal` | string | no | public | |
| `year` | int | no | public | |
| `document_sha256` | sha256 | no | public | of the researcher's copy of the full text, when one was used. Lets a later reader confirm they hold the same file. Never the file itself |
| `source_status_at_export` | string | no | public | `current`, `changed`, `unavailable`, `not_checked`; `changed` means the file hash no longer matched at export time |

### 5.7 `claims[]`

From `groups[]` where `archived_at` is null. Archived groups are omitted; their events remain counted in `integrity`.

| Field | Type | Req | Class | Notes |
| --- | --- | --- | --- | --- |
| `claim_id` | string | yes | public | from `id` |
| `label` | string | no | public | from `label` |
| `text` | string | yes | public | from `claim.claim_text`, the accepted immutable version. The manifest carries claim sentences, not the manuscript. No length limit |
| `text_sha256` | sha256 | yes | public | from `claim.claim_hash`; must equal SHA-256 of `text` |
| `version` | int | yes | public | from `current_version` |
| `status` | string | yes | public | `reviewed`, `draft`, `needs_review` from `effective_status` |
| `reviewed_at` | iso8601 | no | public | from `reviewed_at` |
| `reviewed_by` | string | no | sensitive | contributor `label` |
| `created_at` | iso8601 | yes | public | from `claim.created_at` |
| `evidence` | array | yes | mixed | section 5.7.1; may be empty only when `status` is not `reviewed` |

#### 5.7.1 `claims[].evidence[]`

From `groups[].evidence[]` where `removed_at` is null.

| Field | Type | Req | Class | Notes |
| --- | --- | --- | --- | --- |
| `evidence_id` | string | yes | public | from `id` |
| `source_id` | string | yes | public | must resolve to `sources[]` |
| `role` | string | yes | public | one of `Direct support`, `Background`, `Methodological support`, `Contrasting evidence`, `Limitation`, `Definition`. `Unclassified` is not allowed in a manifest |
| `locator` | object | yes | public | `{ "page": int?, "section": string?, "page_size": [w, h]?, "boxes": [{x0, top, x1, bottom}]? }`. Pages count from 1. Sizes and boxes are in PDF points, measured from the top left of the page |
| `quote_sha256` | sha256 | yes | public | SHA-256 of the complete frozen passage, encoded as UTF-8, exactly as the source record holds it. No normalisation |
| `quote` | string | no | optional | the complete frozen passage. Allowed only when it is at most 300 characters and its SHA-256 is `quote_sha256`. Default: omitted |
| `excerpt` | string | no | optional | a part of the passage, at most 300 characters. Default: omitted |
| `excerpt_sha256` | sha256 | with `excerpt` | optional | SHA-256 of `excerpt`. It is the hash of the excerpt and cannot be compared with `quote_sha256` |
| `note` | string | no | sensitive | from `note`; the researcher's reasoning for the role. A note can hold source wording: the rules for source wording apply to it |
| `added_at` | iso8601 | yes | public | from `created_at` |
| `added_by` | string | no | sensitive | contributor `label` |
| `retrieval` | object | no | public | `{ "query": string, "algorithm": string, "rank": int?, "run_at": iso8601 }` from the search run the passage came from. It shows how the passage was found, not why it was chosen. Absent when the source record holds no search runs |
| `discovery` | array | no | public | how the source entered the library: `{ "origin": string }`, or `{ "origin": "search_run", "provider", "query", "run_at" }` |
| `matched_annotation` | object | no | optional | `{ "tool": string, "date": iso8601-date }` when an annotation made earlier in another tool was matched to this passage. It is the date of the matched annotation, not proof of when the passage was first read |

When `quote`, `excerpt` or a note carries source wording, the package says on what basis it is included (a license, a permission, or an exception the researcher relies on) and names the source. The license of the manifest covers the researcher's own contribution. It grants no rights in third-party wording.

### 5.8 `integrity`

From `audit`, after the converter has verified the source record.

| Field | Type | Req | Class | Notes |
| --- | --- | --- | --- | --- |
| `event_count` | int | yes | public | number of hash-linked decision events in the source record |
| `head_hash` | sha256 | yes | public | the last event hash of the source record |
| `verified` | bool | yes | public | the result of the converter's verification of the source record at projection |
| `verified_at` | iso8601 | yes | public | |
| `model` | string | yes | public | `tamper-evident` (a privileged local user could rewrite the database; the manifest inherits that limit and says so) |
| `events_included` | bool | yes | public | `false` in this version |

`verified` is a statement by the producer. The events are not in the manifest, so a reader cannot recompute the chain from the manifest alone. A reader who holds the source record can: the chain rule, the exact form of the hashed text and test vectors are in `tests/fixtures/evidence_chain/README.md` of the Evidica repository, and `evidica verify` checks a source record. From the manifest alone a reader can check `manifest.sha256` and every `text_sha256`.

### 5.9 `redactions[]`

One entry per field that was removed or replaced at projection: `{ "path": "claims[2].evidence[0].note", "reason": "contains third-party name" }`. Present so that an absent field reads as a decision, not an omission.

### 5.10 `not_provided[]`

One entry per optional block that the manifest does not carry: `{ "block": "search_strategy", "reason": "..." }`. A block is absent either because the source record does not hold it or because it was not supplied at projection. Present so that a reader does not take a missing block for an empty one.

## 6. Validation (0.2 draft)

A manifest is valid when all of the following hold.

1. Required fields present with the stated types; timestamps are ISO 8601 UTC; hashes are 64 lowercase hex. The JSON Schema file states this part.
2. `manifest_version` is `0.2-draft`.
3. Every `claims[].evidence[].source_id` resolves to exactly one `sources[]` entry, every source is used by an evidence item, and every source has at least one persistent identifier.
4. `claims[].text_sha256` equals SHA-256 of `claims[].text` (UTF-8).
5. `claims[].evidence[].role` is in the vocabulary of 5.7.1.
6. Any `quote` is at most 300 characters and its SHA-256 equals `quote_sha256`. Any `excerpt` is at most 300 characters and its SHA-256 equals `excerpt_sha256`. The limit holds for these two fields only.
7. `completeness` is `complete` when the manifest has at least one claim, every claim has `status = reviewed` and at least one evidence item, and `integrity.verified` is true. Otherwise it is `incomplete`.
8. No prohibited content: no `manuscript` or `body` key anywhere, and no string that looks like a filesystem path or an email address.
9. `reviewed_by` and `added_by` hold contributor labels only. `sources[].authors` is bibliographic attribution and is not an actor field.

A converter writes nothing when a rule fails.

## 7. Mapping from `evidica-evidence-chain-v1`

| Export | Manifest |
| --- | --- |
| `format`, `generated_at`, `generator` | `source_record` |
| `groups[].effective_status`, `audit` | `completeness` |
| `manuscript.title` | `project.title` |
| `manuscript.body` | dropped (prohibited) |
| `groups[]` (not archived) | `claims[]` |
| `groups[].claim.*` | `claims[].text`, `text_sha256`, `version`, `created_at` |
| `groups[].effective_status`, `reviewed_at`, `reviewed_by` | `claims[].status`, `reviewed_at`, `reviewed_by` (label) |
| `groups[].evidence[]` (not removed) | `claims[].evidence[]` |
| `evidence[].paper`, `identifiers`, `document_sha256`, `source_status` | `sources[]` (deduplicated by `source_id`) |
| `evidence[].quote` | `quote_sha256`; `quote` and `excerpt` only by the researcher's choice |
| `evidence[].page`, `section`, `boxes`, `page_width/height` | `locator` |
| `evidence[].passage_search_run_id`, `search_rank` and `search_runs[]` (query, algorithm, created_at) | `retrieval`. Exports written before Evidica 1.2.6 have no `search_runs[]`; `retrieval` is then absent and named in `not_provided` |
| `evidence[].provenance[]` | `discovery` (origin, provider, query, time; dedup decisions are dropped) |
| `evidence[].note`, `added_by` | `note` (sensitive), `added_by` (label) |
| `unassigned_evidence[]` | dropped (no claim relation) |
| `events[]` | dropped; counted in `integrity` |
| `audit` | `integrity` |
| all actor names of the included claims and evidence | `contributors[].label` |
| epoch float timestamps | ISO 8601 UTC |

## 8. Producing a manifest

A manifest is produced from one source record and from statements made at projection. The converter reads nothing else: no database and no file of the workspace.

The statements are what a source record cannot hold: `license`, `project.id`, `project.research_question`, `project.contributors`, `project.related_identifiers`, `computational_assistance`, and optionally `search_strategy` and `screening`. They are given in the manifest's own shape. A contributor entry may carry `recorded_as`, the actor names of the source record that its `label` replaces. `recorded_as` is input only and is never written to a manifest.

A converter stops, and writes nothing, when the source record does not verify, when a required statement is missing, when an actor name of an included claim or evidence item has no label, or when the result fails a rule of section 6.

In Evidica:

```bash
evidica manifest evidence-chain_20261227_1530.zip --with project.json --out manifest/
```

```json
{
  "license": "CC-BY-4.0",
  "project": {
    "id": "hand-hygiene-synthetic-demo",
    "research_question": "Do monitoring-and-feedback interventions raise adherence more durably than education alone?",
    "contributors": [
      { "label": "A. Researcher", "role": "Conceptualization, Investigation", "recorded_as": ["A. Researcher"] }
    ]
  },
  "computational_assistance": {
    "evidence_decisions": { "generative_ai": false },
    "claim_drafting": { "generative_ai": false },
    "statement": "No generative model was used for any content in this record."
  }
}
```

Evidica 1.2.6 writes neither `quote` nor `excerpt`. It leaves `note` out unless `--include-notes` is given and lists each note it left out in `redactions`.

## 9. Known gaps

- The search history of the library and the screening decisions are not in the `evidica-evidence-chain-v1` export. They reach a manifest only as statements at projection, and the manifest cannot vouch for them.
- Screening records with reasons, information on a second reviewer, and a disclosure for proposals imported from an agent are planned for the published 0.2. Evidica does not record them yet.
- A source without a persistent identifier cannot be listed, even when the researcher holds the file and its hash.
- One manuscript per manifest; no cross-manuscript claims.
- The events are not in the manifest, so the chain is not recomputable from it (section 5.8).
- No JSON-LD context. No repository-specific identifiers are defined beyond `related_identifiers`.
- The excerpt limit (300 characters) is a placeholder pending a written excerpt policy.

## 10. Abridged example (synthetic)

```json
{
  "manifest_format": "evidica-evidence-manifest",
  "manifest_version": "0.2-draft",
  "generated_at": "2026-12-27T08:13:13Z",
  "generator": { "name": "Evidica", "version": "1.2.6" },
  "source_record": {
    "format": "evidica-evidence-chain-v1",
    "exported_at": "2026-12-27T07:08:12Z",
    "generator": { "name": "Evidica", "version": "1.2.6" }
  },
  "completeness": "incomplete",
  "license": "CC-BY-4.0",
  "project": {
    "id": "hand-hygiene-synthetic-demo",
    "title": "Hand hygiene adherence interventions (SYNTHETIC demo review)",
    "research_question": "Do monitoring-and-feedback interventions raise adherence more durably than education alone?",
    "contributors": [ { "label": "A. Researcher", "role": "Conceptualization, Investigation" } ]
  },
  "computational_assistance": {
    "retrieval": "bm25-v1 (local)",
    "evidence_decisions": { "generative_ai": false },
    "claim_drafting": { "generative_ai": false },
    "statement": "No generative model was used for any content in this record."
  },
  "sources": [
    {
      "source_id": "90000001",
      "identifiers": [ { "scheme": "pmid", "value": "90000001" }, { "scheme": "doi", "value": "10.5555/synth.0001" } ],
      "title": "Electronic monitoring of hand hygiene adherence in intensive care (synthetic)",
      "year": 2024,
      "document_sha256": "9ae371ca9996e8989eac88fb075b4ca771e246d26f2f994ec17a64386319aaaa",
      "source_status_at_export": "current"
    }
  ],
  "claims": [
    {
      "claim_id": "eg_d3417c67629749638001c17ea3c05803",
      "label": "Monitoring + feedback claim",
      "text": "Electronic monitoring with unit-level feedback increases hand hygiene adherence.",
      "text_sha256": "d25c30eaea4aa9c1c2d33524fe5dca489100ef5530029f972f34baeb486a0000",
      "version": 1,
      "status": "reviewed",
      "reviewed_at": "2026-12-27T07:08:12Z",
      "reviewed_by": "A. Researcher",
      "created_at": "2026-12-27T07:08:12Z",
      "evidence": [
        {
          "evidence_id": "eln_c236f5f0359e4f35a9a6c9cbe91e02dd",
          "source_id": "90000001",
          "role": "Direct support",
          "locator": { "page": 1, "section": "Abstract", "page_size": [612, 792], "boxes": [ { "x0": 72.0, "top": 102.07, "x1": 447.14, "bottom": 112.07 } ] },
          "quote_sha256": "0f7f0a5b8d6c4e2a9b1c3d5e7f9a0b2c4d6e8f0a1b3c5d7e9f1a3b5c7d9e1f2a",
          "added_at": "2026-12-27T07:08:12Z",
          "added_by": "A. Researcher",
          "retrieval": { "query": "electronic monitoring feedback adherence", "algorithm": "bm25-v1", "rank": 1, "run_at": "2026-12-27T07:08:12Z" },
          "discovery": [ { "origin": "library_without_search_run" } ]
        }
      ]
    }
  ],
  "integrity": {
    "event_count": 13,
    "head_hash": "b9ff84bca706e518335ec6a537c1be17cb50605e0c6c57c5bc9fab38a04a0000",
    "verified": true,
    "verified_at": "2026-12-27T08:13:13Z",
    "model": "tamper-evident",
    "events_included": false
  },
  "redactions": [
    { "path": "claims[0].evidence[0].note", "reason": "evidence notes were not included in this manifest" }
  ],
  "not_provided": [
    { "block": "search_strategy", "reason": "the Evidence Chain export does not hold the library's search history, and the sidecar does not give it" },
    { "block": "screening", "reason": "the Evidence Chain export does not hold screening decisions, and the sidecar does not give it" }
  ]
}
```

Hash values above are illustrative and padded; a real manifest carries the computed values. With more claims in the record, some of them unreviewed, `completeness` is `incomplete` as shown.

## 11. Versioning and citation

- `manifest_version` follows semantic versioning of the field set. 0.x may break; 1.0 will not remove fields within a major.
- `0.2-draft` marks a manifest written to this draft. It is not the published 0.2, and a later draft may differ.
- The published version is 0.1. Cite it by its DOI: Han, J.-P. (2026). Evidica Evidence Manifest specification, version 0.1. Zenodo. https://doi.org/10.5281/zenodo.22482618
- A manifest written to 0.1 stays a 0.1 manifest. It is not relabelled.

## 12. Open questions

1. Where should a manifest attach in a repository record: the resources of a registration, the supplementary link of a preprint, or a relation to a linked service?
2. Which fields map to existing schema.org or DataCite metadata, and which are new?
3. Is the `contributors[].label` approach (pseudonym allowed, ORCID optional) acceptable for a record that a registration links to?
4. Should `screening` and `search_strategy` live in this record, or in a separate registration-style document that the manifest references?
5. Should a later version carry the events, so that a reader can recompute the chain, and how do the actor labels then relate to the hashed actor names?
6. Can the hash of the researcher's file stand in for a persistent identifier of a source?

## 13. Changes from 0.1

Fields:

- `manifest_version` is `0.2-draft`.
- `generator` is the tool that wrote the manifest. The `converter` keys are gone. `source_record.generator` names the tool that wrote the source record.
- `computational_assistance`: `generative_ai_in_evidence_decisions` is replaced by `evidence_decisions` and `claim_drafting`, each a declaration with an optional description. `other` is new. `retrieval` is optional.
- `claims[].evidence[]`: `excerpt` and `excerpt_sha256` are new. `quote` is allowed only as the complete passage. `retrieval` is optional. `prior_annotation` is renamed `matched_annotation`.
- `integrity.events_included` is new.
- `not_provided` is new.

Rules:

- The 300-character limit holds for `quote` and `excerpt` only (was: every free-text field). Claim texts and statements are never cut.
- `quote_sha256` is the hash of the complete frozen passage. An excerpt has its own hash (was: one hash for both).
- Actor fields hold contributor labels. Bibliographic authors are allowed (was: contributor labels are the only person labels anywhere).
- Assistance is declared by the researcher for evidence decisions and for claim wording separately (was: design rule 2 said nothing in the manifest is generated by a model, and the field for evidence decisions was fixed to `false` for one tool).
- `complete` is defined for the claims in the manifest, needs evidence for every claim, and is stated not to describe search coverage or validity.
- A converter writes nothing when the source record does not verify or a rule fails (was: not stated).
- Source wording: the length limit is a rule of the format, not a permission. The rules for source wording apply to notes. The license of the manifest covers the researcher's contribution only.
- `verified` is the producer's statement, and the specification says what a reader can recompute.
- Locators: page numbering and the unit and origin of boxes are stated.

Text:

- Section 8, "Producing a manifest", is new: a manifest comes from one source record and from statements made at projection, with no database read.
- The gap of 0.1 on search runs is closed by `search_runs[]` in the export of Evidica 1.2.6.
- Section 12 lists open questions without an addressee (was: questions to one organisation).
- A JSON Schema file exists: `src/evidica/evidence_manifest.schema.json` in the Evidica repository.
