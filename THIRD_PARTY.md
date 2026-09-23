# Third-party components

Evidica (the original code in this repository) is released under the MIT
License; see LICENSE. It also builds on the following third-party components,
which are **not** covered by Evidica's license and keep their own terms.

## Python packages (installed at setup from requirements.txt)

| Component | License |
|-----------|---------|
| requests | Apache-2.0 |
| urllib3 | MIT |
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
| Noto Sans KR | SIL Open Font License 1.1 | Evidence Chain Korean PDF audit export |

The complete Noto Sans KR license is bundled at
`evidica/assets/fonts/OFL-NotoSansKR.txt`.

## Web fonts (loaded at runtime from Google Fonts; not redistributed here)

| Font | License |
|------|---------|
| Source Serif 4 | SIL Open Font License 1.1 |
| Inter | SIL Open Font License 1.1 |
| IBM Plex Mono | SIL Open Font License 1.1 |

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
