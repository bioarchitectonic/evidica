# Changelog

Changes in each public release. The private development before 1.2.4 is
summarised in [HISTORY.md](HISTORY.md).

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
