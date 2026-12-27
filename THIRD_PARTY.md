# Third-party components

Evidica (the original code in this repository) is released under the MIT
License; see LICENSE. It also builds on the following third-party components,
which are **not** covered by Evidica's license and keep their own terms.

## Python packages (installed at setup; see requirements.txt and pyproject.toml)

| Component | License |
|-----------|---------|
| requests | Apache-2.0 |
| urllib3 (via requests) | MIT |
| FastAPI | MIT |
| Starlette (via FastAPI) | BSD-3-Clause |
| Pydantic (via FastAPI) | MIT |
| Uvicorn | BSD-3-Clause |
| pdfplumber | MIT |
| pdfminer.six (via pdfplumber) | MIT |
| pypdfium2 / PDFium | BSD-3-Clause / BSD-style |
| ReportLab | BSD-3-Clause |
| pywebview (optional, native-window launcher; requirements-app.txt) | BSD-3-Clause |

## Bundled fonts

| Font | License | Use |
|------|---------|-----|
| Noto Sans KR | SIL Open Font License 1.1 | Korean text in PDF exports |
| Source Serif 4 | SIL Open Font License 1.1 | UI headings |
| Inter | SIL Open Font License 1.1 | UI text; text of the Evidence Chain PDF |
| IBM Plex Mono | SIL Open Font License 1.1 | UI numbers and code; hashes in the Evidence Chain PDF |

The complete license of each font is bundled next to it in
`src/evidica/assets/fonts/` (`OFL-NotoSansKR.txt`, `OFL-SourceSerif4.txt`,
`OFL-Inter.txt`, `OFL-IBMPlexMono.txt`). The three UI fonts are unmodified
files from the google/fonts repository (commit
`47d54ca1ebb14fd864695f1d39dc734f39017c33`), renamed only on disk.

`NotoSansKR-Regular.ttf` is a modified file: a static instance at weight 400,
made for Evidica 1.2.6 from the variable Noto Sans KR file that earlier
versions bundled under the same name (SHA-256
`194018e6b2b293a7964f037b25c0249ce1418bc9ab3c971060a03aa57861e252`). PDF
exports draw a variable font at its default weight, which for that file is
Thin. The instance was made with fontTools 4.69.1,
`instancer.instantiateVariableFont(font, {"wght": 400}, updateFontNames=True)`
on a font opened with `recalcTimestamp=False`, and has SHA-256
`a5de2fc691da377bda97300f151260362cdb606f8809e18904d3ebe251286f07`. It keeps
the name Noto Sans KR and does not use the reserved font name of its license.

`Inter-SemiBold.ttf` is made the same way from the bundled `Inter-Variable.ttf`
(SHA-256 `29160a80ff49ddcab2c97711247e08b1fab27a484a329ce8b813d820dc559031`),
at `{"wght": 600, "opsz": 14}`, for the headings of the Evidence Chain PDF. It
has SHA-256 `b5996a92e34bb74df9080bf429c33cbed0d3b911926659fcf8b8871ac15ca8a4`.
The license of Inter reserves no font name.

## External services (used over the network; no code bundled)

- NCBI E-utilities (PubMed) — subject to NCBI usage policies
- OpenAlex API — requires a user-provided API key and remains subject to
  OpenAlex API terms and rate/budget policies
- Crossref REST API — DOI metadata enrichment; contact email enables the
  polite pool
- Unpaywall API — requires a contact email
- Europe PMC REST API

Only the original Evidica source code is covered by Evidica's MIT License.
Each third-party component remains under its own terms.
