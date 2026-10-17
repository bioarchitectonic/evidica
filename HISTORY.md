# History

Public releases, 1.2.4 onwards, are listed in [`CHANGELOG.md`](CHANGELOG.md).

Evidica was developed privately from May to September 2026. This file records
that period so the public history, which starts with the first commit of this
repository, can be read in context. Dates come from the author's dated version
snapshots; the ones marked (external) are also held by a third party.

## Timeline

- **2026-05**: five PubMed retrieval scripts written for a literature review
  (search, triage extraction, PDF download, open-access lookup). The origin of
  the tool.
- **2026-06-10 to 06-15**: "Almanac", the first single application; renamed
  Evidica a week later.
- **2026-06-18 to 06-30**: **1.0.0**: search, triage, PDF download, citation
  export; one SQLite database; MIT license.
- **2026-07-03** (external): 1.0.0 delivered to a university research lab for a
  literature review.
- **2026-07-04** (external): 1.0.0 submitted for a short open demo at the
  OpenAI Codex developers' meetup, Seoul.
- **2026-07-22**: **1.1.0**: native-window launcher (pywebview), statistics
  glossary.
- **2026-07-25 to 07-30**: **1.1.1**, **1.2.0**, **1.2.1**: open-coverage
  federated search (PubMed, OpenAlex, Europe PMC; Crossref enrichment) with an
  identity table and human dedup review; Evidence Chain (claim anchors, frozen
  passage snapshots, hash-linked event log, audit export). 1.1.1 kept receiving
  edits for four days after 1.2.0 was cut from it, which is why its last edit
  is later.
- **2026-08-18**: **1.2.2**: synthetic demo package
  (`examples/evidence-chain-demo/`), direct PDF sources, review locks on claim
  drift and source change.
- **2026-09-04 to 09-05**: **1.2.3**: simplification pass; used for the
  author's own literature review, which produced the real-use record below.
- **2026-09-06** (external): Evidence Manifest v0.1 specification and a
  real-use example published on Zenodo
  ([10.5281/zenodo.22482618](https://doi.org/10.5281/zenodo.22482618),
  [10.5281/zenodo.22489230](https://doi.org/10.5281/zenodo.22489230)).
- **2026-09-22**: **1.2.4**: first public release. Application logic unchanged
  from 1.2.3; adds the MIT license, public documentation, a test-isolation fix
  (tests could wipe a database inherited through `EVIDICA_DB`), and one UI fix
  (the Evidence Chain summary row).

## License history

1.0.0 was released under the MIT License, and the copy delivered to the lab is
under that license. 1.1.0 through 1.2.3 were private and all rights reserved.
From 1.2.4 the code is MIT again.

## How this history was kept

No public repository existed before 1.2.4. Versions were kept as dated
snapshots with build hash manifests on the author's machine, and the dates
above are the last source edits in each snapshot. None of this is public
development history; that starts with this repository's first commit. For how
the code was written, including the use of language models, see
[README → How this was built](README.md#how-this-was-built).
