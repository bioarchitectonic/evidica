# Changelog

Changes in each public release. The private development before 1.2.4 is
summarised in [HISTORY.md](HISTORY.md).

## 1.2.6 (2026-12-28)

### Fixed

- The Evidence Chain audit log keeps its order when the system clock repeats a
  value or steps back, and when two requests overlap. Each event is now
  recorded with a time later than the event before it. Before, two such events
  could be read back out of order; the chain then failed verification and
  stayed that way, because events cannot be changed. A coarse clock makes this
  possible in ordinary use: on Windows with Python 3.11 or 3.12 the clock
  advances in steps of about 16 ms. Chains and exports that verified before are
  not affected.
- The footer of the page shows the version that is running. In 1.2.5 it still
  said v1.2.4.
- A restore that is rejected no longer leaves the backup file open. On Windows
  an open file cannot be deleted or replaced, so the rejected backup stayed
  locked for a while.
- PDF exports are drawn at regular weight. The bundled Noto Sans KR was a
  variable font, and PDF exports drew it at its default weight, which is Thin.

### Added

- Evidica is on PyPI: `pip install evidica` installs it with an `evidica`
  command. `python -m evidica.cli` still works.
- The Evidence Chain export (`evidence-chain.json`) carries three more fields:
  `generator`, `search_runs` and `events[].event_json`, the exact text that was
  hashed for each event. The format name stays `evidica-evidence-chain-v1`.
- `evidica verify <export>` checks an exported Evidence Chain from its files
  alone: the files against `manifest.sha256`, the event chain, the audit block,
  and the claims, the evidence and the reviews against what the chain holds. A
  head hash recorded elsewhere then covers which claims there are, their texts,
  their evidence and its roles, and the reviews that stand. It needs no
  database. Exports from 1.2.5 and earlier verify too.
- The event that records an attachment holds the passage as it was frozen: the
  SHA-256 of the quote, the page and the file hash. `evidica verify` compares
  them with `evidence-chain.json`, and the page in the export with the copy of
  the record it carries, so a head hash recorded elsewhere also covers the
  quotes of evidence attached from 1.2.6 on. What the Markdown file, the PDF
  and the web page show is covered by `manifest.sha256` only, as before.
  Events written by earlier versions are not changed, and their exports verify
  as before.
- The export zip holds `evidence-chain.html`: the report as one web page that
  opens from the file with no network request and checks its own copy of the
  record.
- `evidica manifest <export> --with <file> --out <folder>` projects an export
  to an Evidence Manifest in the 0.2 draft. Evidence notes are left out unless
  `--include-notes` is given. A JSON Schema for the draft ships in the package,
  and the draft of the specification is in `docs/evidence-manifest/`.
- Test vectors for the Evidence Chain hash rule, in
  `tests/fixtures/evidence_chain/`, that another implementation can run.
- Continuous integration: the tests on Ubuntu and macOS with Python 3.11 to
  3.15, a build-and-install check, and the tests on Windows as a job that
  reports without blocking. On Windows the mode of the settings file is not
  checked, because Windows has no file mode 600.

### Changed

- The Evidence Chain PDF and Markdown reports are redesigned: a summary with
  the export time, the head hash and the command that checks the export; each
  claim with its status, reviewer and evidence; the sources; and the decision
  history as a table with times and hash prefixes.
- Evidica needs Python 3.11 or newer.
- The package moved to `src/evidica/`. The launch scripts work as before, and
  a clone still keeps its data in `evidica_work/` inside the folder.
- An installed copy keeps its data in `~/Evidica` wherever it is installed.
- `requirements.txt` no longer pins urllib3.
- An archived claim no longer makes an export incomplete. An export is
  complete when every claim that is not archived is reviewed, as the app
  already showed it.
- The synthetic demo is regenerated with 1.2.6. Its record holds all eight
  kinds of event in 19 events, and its folder holds the PDF and the web page
  of the export next to the JSON and the Markdown report.

## 1.2.5 (2026-10-17)

### Fixed

- Importing Evidica no longer creates folders. A copy installed into
  site-packages defaults to `~/Evidica` instead of writing next to its own
  code; a source checkout keeps `evidica_work/`, and `EVIDICA_WORK_DIR` still
  overrides both.
- BibTeX keys (first author's surname + year) no longer collide within an
  export: repeats get `a`, `b`, `c` suffixes.

### Changed

- The UI fonts (Source Serif 4, Inter, IBM Plex Mono; SIL OFL 1.1) ship with
  Evidica, so the interface makes no third-party request.
- The Citation export's `.csv` holds references only (stream, paper_id, pmid,
  doi, citation); the full table remains the Library CSV export.
- A BibTeX citation export is a `.bib` file.
- `CITATION.cff` and README "How to cite" give the Zenodo DOI that covers all
  versions.

### Added

- Library → Export → PDF: the papers and fields of the Markdown export as one
  PDF, one section per stream.

## 1.2.4 (2026-09-22)

First public release, under the MIT License. Application logic is unchanged
from the last private build (1.2.3); the release adds public documentation, a
test-isolation fix and one UI fix.
