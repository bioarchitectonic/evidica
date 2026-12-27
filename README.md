# Evidica

[![CI](https://github.com/bioarchitectonic/evidica/actions/workflows/ci.yml/badge.svg)](https://github.com/bioarchitectonic/evidica/actions/workflows/ci.yml)

Evidica is a local literature-review workspace: search, screening, citations,
and a manuscript editor in which every claim is tied to the exact passage a
person chose, with that decision kept on record.

![Synthesis tab with the Evidence Chain rail](https://raw.githubusercontent.com/bioarchitectonic/evidica/main/docs/img/synthesis.png)

https://github.com/user-attachments/assets/95c75409-cfee-434e-a4e4-a9329c2948da

*Walkthrough (22 s), recorded at 1.2.4.*

## Why Evidica

Evidica was built to run a real literature review, a project on congenital
tricuspid valve malformation and 22q11.2 deletion (DiGeorge) syndrome. It
started as four separate Python scripts for search, triage, PDF download, and
open-access lookup, and grew into one shared workspace that adds citation
management, a manuscript editor (Synthesis), and an Evidence Chain that traces
a citation back to the reasoning behind it.

It is for anyone doing research who wants one coherent workspace instead of
tools that scatter attention and data. Everything is stored in SQLite files in
one work folder, and the app takes a backup before schema migrations and before
the Library is cleared or restored.

Evidica does not judge whether a claim is supported, contradicted, or true. It
takes you back to the source passages a person selected. Every evaluation and
judgment is the user's; Evidica only records the trace.

## What it does

- **Overview**: project progress from the deduplicated Library (identified →
  screened → included → PDFs). Provider and API details stay out of this view.
- **Search**: type one query and run it across every ready database at once
  (per-database native queries live under *Advanced*). Search History preserves
  raw hits, unique papers, overlaps, failures, exact queries, and timestamps;
  re-searching never wipes curation. OpenAlex needs a free API key
  (openalex.org → Settings → API keys).
- **Library**: tag a paper (core / keep / maybe), set its stream, *Sync ⇄
  Obsidian* to reconcile tags with your notes, *Export* to CSV or a Markdown
  bundle (also as one PDF), and *Download PDFs* to fetch open-access full
  texts. *Index PDFs* makes every downloaded PDF searchable in Find Evidence.
  **Active / Archived / All** tidies the workspace without changing screening
  tags, PRISMA counts, PDFs, or search provenance.
- **Statistics glossary**: expanding an abstract shows **statistics chips**,
  the methods found in the title and abstract by offline word matching against
  a curated glossary of 36 methods (effect sizes, meta-analysis models,
  heterogeneity and publication-bias tests, risk-of-bias tools, survival
  analysis). Each chip opens a reference card with the formula, when to
  use it, assumptions, pitfalls, and a source. It is a reading aid, not a
  judgement: no model, no inference, no network.
- **Synthesis**: write your own draft, select an exact claim, and create an
  **Evidence Group**. *Find Evidence* ranks local PDF passages with BM25;
  attaching a passage freezes its quote, page, and file hash, records a human
  role and note, and inserts the managed citation in the same transaction.
  Claim drift, source-file change, and manual citation edits lock review until
  a human resolves them.
- **Citation**: every Library paper as a finished reference (MLA / APA /
  Chicago / Harvard / BibTeX), exportable as a `.zip` with a Markdown list
  grouped by stream (BibTeX: a `.bib` file with unique keys) and a
  references-only `.csv` (stream, IDs, citation).

![Library tab with a statistics reference card open](https://raw.githubusercontent.com/bioarchitectonic/evidica/main/docs/img/library.png)

![Evidence Chain report of the synthetic demo: claims with their evidence, the sources, and the decision history](https://raw.githubusercontent.com/bioarchitectonic/evidica/main/docs/img/evidence-chain-report.png)

*Evidence Chain report, exported as PDF: each claim with the passages a person
chose for it, the sources, and every decision with its hash. The data is a
synthetic sample.*

## Install and run

Evidica needs Python 3.11 or newer and is tested on macOS and Linux. The
native-window launcher needs Python 3.11 to 3.13. The repository also includes
a Windows launcher, which is not regularly tested.

```bash
python3 -m venv evidica-env
./evidica-env/bin/python -m pip install evidica
./evidica-env/bin/evidica serve
```

Evidica opens in your browser at `http://localhost:8000`. If port 8000 is in
use, it picks the next free port. A copy installed this way keeps its data in
`~/Evidica`.

To run it from a clone instead, with the tested versions of what it needs:

```bash
git clone https://github.com/bioarchitectonic/evidica.git
cd evidica
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt   # the tested versions
./.venv/bin/python -m pip install -e .
./.venv/bin/evidica serve
```

With `-e` the clone stays the place Evidica runs from, and your data is kept
in `evidica_work/` inside it.

Without a terminal, from a clone:

- **macOS**: double-click `start_mac.command` (first run sets up the
  environment, about a minute). `start_mac_app.command` opens the same app in
  its own window instead of a browser tab (installs `pywebview`).
- **Windows**: double-click `start_windows.bat`.

### Try it with the synthetic demo

The repository ships a fully synthetic example (fabricated papers, PDFs, and
manuscript). In a clone, build it into an empty folder and serve from that
folder; your real `evidica_work/` is never touched.

```bash
./.venv/bin/python -m pip install -r requirements-dev.txt
EVIDICA_WORK_DIR=/tmp/evidica_demo ./.venv/bin/python examples/evidence-chain-demo/make_mock_evidence_chain.py
EVIDICA_WORK_DIR=/tmp/evidica_demo ./.venv/bin/evidica serve
```

Open the **Synthesis** tab: the Evidence Chain rail shows four claims
(reviewed 2 · draft 1 · needs_review 1). See
[`examples/evidence-chain-demo/`](https://github.com/bioarchitectonic/evidica/tree/main/examples/evidence-chain-demo) for what each
one demonstrates.

### Settings (optional)

Set these in your shell profile, or enter them in the app's Settings:

```bash
export EVIDICA_EMAIL="you@your-institution.edu"   # NCBI, Crossref and Unpaywall contact
export NCBI_API_KEY="your-key"                     # optional, raises the NCBI rate limit
export OPENALEX_API_KEY="your-key"                 # required for OpenAlex
export EVIDICA_WORK_DIR="$HOME/Desktop/evidica_work"
export EVIDICA_OBSIDIAN="$HOME/path/to/your-vault" # for triage sync
```

Values entered in the app's Settings are stored in `evidica_settings.json` in
the work folder (file mode 600 on macOS and Linux), and environment variables
override them. In a clone the work folder is `evidica_work/`, which is
git-ignored.

### Command line

```bash
evidica search "hand hygiene adherence" --stream s1
evidica triage-sync
evidica download --triage core
evidica status
evidica serve
```

An exported Evidence Chain can be checked from its files alone, on a computer
that has never held the project:

```bash
evidica verify evidence-chain.zip
```

It can also be turned into an Evidence Manifest, a record for other people
that holds no manuscript and no source text:

```bash
evidica manifest evidence-chain.zip --with project.json --out manifest/
evidica manifest evidence-chain.zip --with project.json --out manifest-with-notes/ --include-notes
```

The first form leaves the evidence notes out and says so in the manifest. The
second one releases them. The `--with` file is described under "From an export
to an Evidence Manifest" in [`EVIDENCE_CHAIN.md`](https://github.com/bioarchitectonic/evidica/blob/main/EVIDENCE_CHAIN.md).

## Coverage boundaries

Evidica federates **PubMed, OpenAlex, and Europe PMC**. Crossref only fills
missing DOI-associated metadata in the background. This is open-coverage
retrieval, not a claim of publication-complete retrieval. Licensed databases
such as Embase, CENTRAL, Scopus, and Web of Science require institutional
entitlements and are intentionally outside this build.

Provider relevance ranks are preserved in Search History and are never blended
into one invented score. Exact PMID, normalized DOI, and provider-native IDs
can collapse automatically; title/author/year similarity only creates a human
review candidate. Repeated appearances remain attached to every originating
run until that review is resolved. See [`COVERAGE_BETA.md`](https://github.com/bioarchitectonic/evidica/blob/main/COVERAGE_BETA.md)
for the data and audit contract.

## Evidence Chain

An Evidence Group is a versioned claim anchor plus one or more frozen passage
snapshots. The chain records compact discovery provenance (`search run →
provider query/rank → dedup state`), the exact PDF passage and file SHA-256,
its managed citation cluster, and the named local actor's decision history.

Review remains human-only: Evidica does not infer support, contradiction, or
truth. A group can be marked **Reviewed** only when its claim and citation are
anchored, it has at least one current source snapshot, and every evidence link
has a classified role. The append-only event ledger is SHA-256 hash-linked and
**tamper-evident**, not an authentication or tamper-proof security system.

**Export audit** produces a ZIP with JSON, Markdown, a Korean-capable PDF, a
web page that checks its own copy of the record, and a SHA-256 manifest.
Provider raw payloads and source PDFs are intentionally excluded.
`evidica verify` checks such an export from its files alone. See
[`EVIDENCE_CHAIN.md`](https://github.com/bioarchitectonic/evidica/blob/main/EVIDENCE_CHAIN.md) for the schema, API, and audit
contract.

## Manual PDF → evidence workflow

Publishers and library portals often block automated full-text retrieval.
Evidica treats manual attachment as a first-class path rather than a failure:

1. Retrieve the PDF through a route you are authorised to use.
2. Open **Synthesis → PDF sources** and choose one route:
   - **From Library**: attach it to an existing Library paper.
   - **Upload PDF directly**: keep it as a Manuscript-only source without
     creating a placeholder Library paper.
3. Evidica stores Direct PDFs by SHA-256, reuses identical uploads, and
   extracts searchable passages with their page coordinates locally.
4. Write or select a passage in the editor and choose **Find Evidence**.
5. Before a Direct PDF is cited for the first time, confirm its proposed title
   and authors. Year, journal, and DOI are optional; an unknown year is `n.d.`.

Results are lexical retrieval, not generated answers. Each result preserves the
exact extracted text, PDF page, and highlight rectangles. Image-only scans are
marked **Needs OCR** and are not silently treated as searchable evidence. If an
explicit PMID or DOI in a Direct PDF exactly matches a Library paper, Evidica
offers a user-approved **Link**; it never links by title guesswork.

## Data and network

Your Library, manuscript drafts, passage index, and PDFs stay in the work
folder on your machine (`~/Evidica` for an installed copy, `evidica_work/` in
a clone): `evidica.db`, `evidica_manuscripts.db`, and the rebuildable
`evidica_index.db`.

There is no language model inside Evidica, no telemetry, and no account.
Network requests go only to:

- the literature providers you search: NCBI E-utilities (PubMed), OpenAlex,
  Europe PMC; Crossref for DOI metadata; Unpaywall for open-access locations;
- the open-access locations those services return, when you download PDFs.

The UI fonts ship with Evidica, so the interface itself makes no third-party
request.

## How this was built

Evidica's code, tests, and documentation were generated and iterated with the
help of several large language models. The feature ideas, data schemas,
architecture, and the documents that need a human voice (this README among
them) were planned and written by the developer; the models carried out those
incremental plans, and many revisions went back and forth between the models
and the developer.

Every feature in Evidica (search, triage, citation import and export,
settings, Obsidian sync, the statistics glossary, the Synthesis editor, and the
Evidence Chain) was planned and designed by the developer, as were the first
drafts of the documents. The decision to make no AI API calls inside Evidica is
the developer's: the app is local-first, fully traceable, and deterministic in
its outputs, because a scientific manuscript has to be defensible and a mistake
in the reasoning behind a citation is costly. Only code generation, the
implementation of each component, and the corresponding revisions were
assisted by the models. VS Code and a simplification audit (the "ponytail"
pass) were the main developer tools.

Timeline: the first build started in May 2026 with OpenAI Codex (GPT-5.5) in
VS Code. v1.0.0 was polished with Claude Code (Opus 4.8) and submitted to the
OpenAI Codex developers' meetup in Seoul on 4 July 2026 for a short open demo.
Development then moved to Claude Cowork. Later versions used GPT-5.6 to
implement the code for each architectural step, Opus 5 for smaller agentic
tasks, and Fable 5 for the final audits; the developer documented each feature
while running the real literature review. For 1.2.5, the developer set the
scope and reviewed each change as a separate patch; Claude (Opus 5.5)
implemented and tested the patches, Fable 5.1 reviewed the release checks, and
the developer ran the build locally before publishing. For 1.2.6, the
developer went back and forth on ideas with Claude (Fable 5.2). The refinement
of the Evidence Chain started from the developer's idea, Fable 5.2 extended
it, and the developer made the final decisions. Fable 5.2 implemented and
tested the patches, and separate Fable 5.2 sessions that had no part in
writing the code reviewed the parts that check an export.

Human review: every increment was reviewed and revised by the developer before
the next one, the test suite runs on every build (326 tests at 1.2.6), a
simplification audit preceded this release, each UI flow was tested by hand,
and the app was used on the developer's own literature review. The real-use
record on Zenodo was produced from that corpus; its claim sentences were
written for the record and are not the clinical manuscript itself.

## Roadmap

- Split the two largest modules (`src/evidica/db.py`, `src/evidica/web/app.py`)
  and the single-file UI into reviewable units; docstrings for the public
  functions.
- A general user guide and a documentation site; CONTRIBUTING and
  CODE_OF_CONDUCT.

## History

Evidica was developed privately from May to September 2026. Version 1.2.4 is
the first public release. Its application logic is unchanged from the last
private build (1.2.3); the release adds the MIT license, public documentation,
a test-isolation fix, and one CSS fix. See [`HISTORY.md`](https://github.com/bioarchitectonic/evidica/blob/main/HISTORY.md).
Changes since then are listed in [`CHANGELOG.md`](https://github.com/bioarchitectonic/evidica/blob/main/CHANGELOG.md).

## How to cite

See [`CITATION.cff`](https://github.com/bioarchitectonic/evidica/blob/main/CITATION.cff). To cite Evidica, use the DOI that covers
all versions; it always resolves to the latest release:

- Han, J.-P. (2026). *Evidica: a local literature-review workspace with
  claim-level evidence records.* Zenodo. https://doi.org/10.5281/zenodo.22949795

Each release also has its own DOI on Zenodo, for citing the exact version you
used. The record format Evidica exports to is published separately:

- Han, J.-P. (2026). *Evidica Evidence Manifest specification, version 0.1.*
  Zenodo. https://doi.org/10.5281/zenodo.22482618
- Han, J.-P. (2026). *Evidica Evidence Manifest, version 0.1, real-use example
  (retrospective anchoring).* Zenodo. https://doi.org/10.5281/zenodo.22489230

## License

MIT. See [`LICENSE`](https://github.com/bioarchitectonic/evidica/blob/main/LICENSE). The Evidica name and logo are not covered by the
MIT license. Third-party components keep their own licenses; see
[`THIRD_PARTY.md`](https://github.com/bioarchitectonic/evidica/blob/main/THIRD_PARTY.md).

One folder differs: the draft of the Evidence Manifest specification in
[`docs/evidence-manifest/`](https://github.com/bioarchitectonic/evidica/tree/main/docs/evidence-manifest) is under CC BY 4.0, as the
published version 0.1 is. Its JSON Schema and the code that uses it are MIT.
