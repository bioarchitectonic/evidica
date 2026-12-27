# Evidence Chain Demo Package (100% synthetic)

Date: 2026-08-18 · Generated with Evidica v1.2.2

Everything here is **fabricated**: paper titles, authors, journals, identifiers
(PMID `9000xxxx`, DOI `10.5555/synth.*`), PDF contents, the manuscript text,
and the reviewer name ("A. Researcher"). No real project data was read or
written. The package exists so that (a) a new user can see what a finished
Evidence Chain looks like before building one, and (b) an open, non-sensitive
example package exists for work on repository interoperability (for example,
projecting an audit export into an Evidence Manifest).

## What's in `out/`

| File | What it is |
| --- | --- |
| `evidence-chain-demo.zip` | The real audit export, exactly as Evidica produces it |
| `unpacked/evidence-chain.json` | Machine-readable chain: manuscript, groups, claims, frozen quotes, roles, provenance, event log, audit result |
| `unpacked/evidence-chain.md` | The same chain as a human-readable report |
| `unpacked/manifest.sha256` | SHA-256 of the JSON, Markdown, and PDF report (the PDF is inside the zip; verify with `shasum -c` after unzipping) |
| `demo-summary.json` | What the generator created, with final group states |

## What the demo demonstrates

Four claims in a tiny synthetic review about hand-hygiene adherence, walked
through Evidica's real code paths (the same HTTP contract the app uses):

1. **Monitoring + feedback claim** — `reviewed`. Three evidence links from
   three papers, including one **Contrasting evidence** role: a reviewed claim
   is allowed to carry disagreeing sources; the human classified them.
2. **Education-only decay claim** — `reviewed`. Single direct support.
3. **Audit overestimation claim** — `draft`. Two links from one paper
   (**Direct support** + **Limitation**), left deliberately unreviewed — the
   export marks the whole package `verification_status: incomplete`, which is
   the honest state.
4. **Opportunity definition claim** — `needs_review`. After evidence was
   attached, the claim sentence was reworded. The anchor no longer matches, so
   Evidica locked the group instead of guessing. A human must re-select the
   claim text.

Also included: one item in the legacy **Unassigned Evidence** inbox (v1.1-style
citation evidence that was never assigned to a claim), and a tamper-evident
event log (13 hash-linked human actions) that `GET
/api/manuscript/evidence-chain/verify` reports as `valid: true`.

## Regenerate it

From the Evidica app root (install `requirements.txt` + `requirements-dev.txt`):

```bash
python examples/evidence-chain-demo/make_mock_evidence_chain.py
```

Each run creates a throwaway `EVIDICA_WORK_DIR` in the system temp folder —
your real `evidica_work/` is never touched.

## Browse it in the app UI

To explore the chain in Evidica itself rather than in files, build the demo
into an **empty** folder and serve from the same folder:

```bash
EVIDICA_WORK_DIR=/tmp/evidica_demo python3 examples/evidence-chain-demo/make_mock_evidence_chain.py
EVIDICA_WORK_DIR=/tmp/evidica_demo PYTHONPATH=src python3 -m evidica.cli serve
```

In the browser, open the **Synthesis** tab: the Evidence Chain rail shows the
four groups (reviewed 2 · draft 1 · needs_review 1) plus one Unassigned
Evidence item; the Library tab holds the six synthetic papers. Your real
`evidica_work/` is untouched throughout (double-clicking the app as usual
always opens your real library).
