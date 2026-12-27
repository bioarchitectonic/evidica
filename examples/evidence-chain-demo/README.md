# Evidence Chain Demo Package (100% synthetic)

Date: 2026-12-27 · Generated with Evidica v1.2.6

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
| `unpacked/evidence-chain.pdf` | The report as a PDF |
| `unpacked/evidence-chain.html` | The report as one web page that checks its own copy of the record when it is opened |
| `unpacked/manifest.sha256` | SHA-256 of the four files above |
| `demo-summary.json` | What the generator created, with final group states |

To check the export from its files alone:

```bash
evidica verify examples/evidence-chain-demo/out/evidence-chain-demo.zip
```

## What the demo demonstrates

Four claims in a tiny synthetic review about hand-hygiene adherence, walked
through Evidica's real code paths (the same HTTP contract the app uses):

1. **Monitoring + feedback claim**: `reviewed`. Three evidence links from
   three papers, including one **Contrasting evidence** role: a reviewed claim
   is allowed to carry disagreeing sources; the human classified them. The
   third source was attached as `Unclassified` and given its role and note
   afterwards.
2. **Education-only decay claim**: `reviewed`, claim version 2. Single direct
   support. After the evidence was attached, the sentence was reworded
   ("rarely" became "seldom"), so its anchor was lost. A human linked the
   claim to the new sentence and reviewed it after that.
3. **Audit overestimation claim**: `draft`. Two links from one paper
   (**Direct support** + **Limitation**), left deliberately unreviewed, so the
   export marks the whole package `verification_status: incomplete`, which is
   the honest state. On the way its label was corrected, a passage from the
   wrong paper was attached and removed, and its citation was edited by hand
   in the text and then repaired.
4. **Opportunity definition claim**: `needs_review`. After evidence was
   attached, the claim sentence was reworded. The anchor no longer matches, so
   Evidica locked the group instead of guessing. A human must re-select the
   claim text.

Also included: one item in the legacy **Unassigned Evidence** inbox (v1.1-style
citation evidence that was never assigned to a claim), and a tamper-evident
event log of 19 hash-linked human actions with all eight kinds of event, which
`evidica verify` and `GET /api/manuscript/evidence-chain/verify` report as
valid. Each attachment event holds the hash of its quote, its page and its file
hash, so the head hash covers the seven passages.

## Regenerate it

From the Evidica app root (install `requirements.txt` + `requirements-dev.txt`):

```bash
python examples/evidence-chain-demo/make_mock_evidence_chain.py
```

Each run creates a throwaway `EVIDICA_WORK_DIR` in the system temp folder, so
your real `evidica_work/` is never touched. A run writes new ids, times and
hashes, so the files in `out/` differ after every run.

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
