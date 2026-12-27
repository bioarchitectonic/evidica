# Evidence Manifest specification (draft)

This folder holds the working draft of the next version of the Evidica
Evidence Manifest specification.

- [`evidence-manifest-0.2-draft.md`](evidence-manifest-0.2-draft.md): the
  draft. Its changes from 0.1 are in section 13.
- The JSON Schema for the draft is in the package:
  [`src/evidica/evidence_manifest.schema.json`](../../src/evidica/evidence_manifest.schema.json).
- `evidica manifest` writes a manifest to this draft. See "From an export to an
  Evidence Manifest" in [`EVIDENCE_CHAIN.md`](../../EVIDENCE_CHAIN.md).

## Status

The published version is 0.1: https://doi.org/10.5281/zenodo.22482618. This
draft is not published and can change. A manifest written to it says
`0.2-draft` and is not a 0.2 manifest.

## License

The text and the examples in this folder are licensed under the Creative
Commons Attribution 4.0 International license (CC BY 4.0,
https://creativecommons.org/licenses/by/4.0/), as the published version 0.1
is. Copyright (c) 2026 Jeong-Pyo Han.

The rest of the repository is under the MIT license (see
[`LICENSE`](../../LICENSE)). That includes the JSON Schema file and the code
that reads and writes manifests. The JSON examples in this folder may also be
used under the MIT license, so that a piece copied into a program does not
change the license of that program.
