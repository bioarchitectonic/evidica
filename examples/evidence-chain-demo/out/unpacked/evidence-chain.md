# Evidence Chain: Hand hygiene adherence interventions: SYNTHETIC demo review

| | |
| --- | --- |
| Exported | 2026-12-27 21:49 UTC |
| Completeness | **Incomplete**, 2 of 4 claims reviewed |
| Decision history | 19 events, chain valid |
| Written by | Evidica 1.2.6 |
| Head hash | `5a0f98a3710288f12f16f91adb0a445fbdd179165c6459a499aabe9b9cf34cb9` |
| Check this export | `evidica verify <this export, as a zip or a folder>` |

## Claims and evidence

### C1. Monitoring + feedback claim (Reviewed)

Claim version 1 · reviewed by A. Researcher, 2026-12-27 21:49 UTC

Electronic monitoring with unit-level feedback increases hand hygiene adherence in intensive care.

- **Direct support** · S1 Example A, Sample B, Placeholder C (2024). Electronic monitoring of hand hygiene adherence in intensive care: a cluster randomized trial (SYNTHETIC).
  Page 1 · Abstract · file at export: current

  > A fabricated cluster randomized trial of electronic monitoring with unit-level feedback. Adherence rose from 61% to 78% (odds ratio 2.1, 95% CI 1.6 to 2.8).

  Note: Synthetic cluster RCT; OR 2.1 (1.6-2.8).

- **Direct support** · S2 Example L, Sample M (2025). Feedback dashboards and unit-level adherence: a stepped-wedge trial (SYNTHETIC).
  Page 2 · Results · file at export: current

  > Ward feedback dashboards showing unit-level adherence added six percentage points over electronic monitoring alone. The effect persisted across every step of the synthetic wedge.

  Note: Synthetic stepped-wedge; dashboards +6 points.

- **Contrasting evidence** · S3 Example F, Sample G, Placeholder H (2022). Education-only programmes and hand hygiene adherence: a synthetic systematic review and meta-analysis (SYNTHETIC).
  Page 3 · Discussion · file at export: current

  > Education-only interventions rarely sustained hand hygiene adherence without an environmental or feedback component.

  Note: Education-only pooled effect small and unstable: the effect is not from awareness alone.

### C2. Education-only decay claim (Reviewed)

Claim version 2 · reviewed by A. Researcher, 2026-12-27 21:49 UTC

Education-only programmes seldom sustain adherence beyond six months.

- **Direct support** · S3 Example F, Sample G, Placeholder H (2022). Education-only programmes and hand hygiene adherence: a synthetic systematic review and meta-analysis (SYNTHETIC).
  Page 2 · Results · file at export: current

  > The pooled odds ratio for education-only programmes was 1.3 with substantial heterogeneity, I2 of 74 percent. Adherence gains from education alone decayed toward baseline within six months in nine of eleven synthetic trials.

  Note: Decay to baseline within six months in 9/11 synthetic trials.

### C3. Audit overestimation claim (Draft)

Claim version 1 · not reviewed

Direct observation audits overestimate baseline adherence.

- **Direct support** · S4 Example I, Sample J (2021). Observer effects in direct hand hygiene audits: quantifying the Hawthorne effect (SYNTHETIC).
  Page 1 · Abstract · file at export: current

  > A fabricated comparison of overt and covert observation. Overt audits overestimated adherence by 17 percentage points.

  Note: Overt vs covert gap of 17 points in the synthetic comparison.

- **Limitation** · S4 Example I, Sample J (2021). Observer effects in direct hand hygiene audits: quantifying the Hawthorne effect (SYNTHETIC).
  Page 3 · Limitations · file at export: current

  > The Hawthorne effect was largest during the first audit week, and the synthetic comparison covered a single setting only.

  Note: Single synthetic setting; first-week effect largest.

### C4. Opportunity definition claim (Needs review)

Claim version 1 · not reviewed: anchor missing

Throughout this review, an adherence opportunity follows the WHO five moments definition.

- **Definition** · S5 Example K (2020). Defining the hand hygiene opportunity: the WHO five moments framework in practice (SYNTHETIC).
  Page 1 · Abstract · file at export: current

  > A fabricated definitional paper. An opportunity is any of the five WHO moments requiring hand hygiene, counted once per moment.

  Note: Counting rule: once per moment per patient contact.

## Sources

| | Source | Identifiers | File hash | At export | Used in |
| --- | --- | --- | --- | --- | --- |
| S1 | Example A, Sample B, Placeholder C (2024). Electronic monitoring of hand hygiene adherence in intensive care: a cluster randomized trial (SYNTHETIC). Journal of Synthetic Hospital Epidemiology | PMID 90000001, DOI 10.5555/synth.0001 | `1c10f1c1bc4a` | current | C1 |
| S2 | Example L, Sample M (2025). Feedback dashboards and unit-level adherence: a stepped-wedge trial (SYNTHETIC). Journal of Synthetic Hospital Epidemiology | PMID 90000006, DOI 10.5555/synth.0006 | `7f843995ab76` | current | C1 |
| S3 | Example F, Sample G, Placeholder H (2022). Education-only programmes and hand hygiene adherence: a synthetic systematic review and meta-analysis (SYNTHETIC). Synthetic Review Archive | PMID 90000003, DOI 10.5555/synth.0003 | `9951ab12c66a` | current | C1, C2 |
| S4 | Example I, Sample J (2021). Observer effects in direct hand hygiene audits: quantifying the Hawthorne effect (SYNTHETIC). Synthetic Methods in Epidemiology | PMID 90000004, DOI 10.5555/synth.0004 | `19b905569741` | current | C3 |
| S5 | Example K (2020). Defining the hand hygiene opportunity: the WHO five moments framework in practice (SYNTHETIC). Synthetic Guidelines Review | PMID 90000005, DOI 10.5555/synth.0005 | `d32a11de5058` | current | C4 |

## Decision history

| Time (UTC) | Decision | Claim | By | Hash |
| --- | --- | --- | --- | --- |
| 2026-12-27 21:49:56 | Claim created | C1 | A. Researcher (Author) | `000a53cdec` |
| 2026-12-27 21:49:56 | Evidence attached: Direct support | C1 | A. Researcher (Author) | `7c969d90d8` |
| 2026-12-27 21:49:56 | Evidence attached: Direct support | C1 | A. Researcher (Author) | `77c65c169a` |
| 2026-12-27 21:49:56 | Evidence attached: Unclassified | C1 | A. Researcher (Author) | `b0bd894cbb` |
| 2026-12-27 21:49:56 | Evidence changed: Contrasting evidence | C1 | A. Researcher (Author) | `072e706c8c` |
| 2026-12-27 21:49:56 | Reviewed | C1 | A. Researcher (Author) | `88aeab4481` |
| 2026-12-27 21:49:56 | Claim created | C2 | A. Researcher (Author) | `0c2b147f00` |
| 2026-12-27 21:49:56 | Evidence attached: Direct support | C2 | A. Researcher (Author) | `0f51a99c6c` |
| 2026-12-27 21:49:56 | Claim linked again: version 2 | C2 | A. Researcher (Author) | `17f7d01e09` |
| 2026-12-27 21:49:56 | Reviewed | C2 | A. Researcher (Author) | `7c7b5c97e6` |
| 2026-12-27 21:49:56 | Claim created | C3 | A. Researcher (Author) | `28e168e947` |
| 2026-12-27 21:49:56 | Claim renamed: Audit overestimation claim | C3 | A. Researcher (Author) | `cd36816752` |
| 2026-12-27 21:49:56 | Evidence attached: Direct support | C3 | A. Researcher (Author) | `8aac38ca0b` |
| 2026-12-27 21:49:56 | Evidence attached: Limitation | C3 | A. Researcher (Author) | `8d5a7b986d` |
| 2026-12-27 21:49:56 | Evidence attached: Background | C3 | A. Researcher (Author) | `1d1814b418` |
| 2026-12-27 21:49:56 | Evidence removed | C3 | A. Researcher (Author) | `175cdcfaa5` |
| 2026-12-27 21:49:56 | Citation repaired | C3 | A. Researcher (Author) | `4b211f8ade` |
| 2026-12-27 21:49:56 | Claim created | C4 | A. Researcher (Author) | `6640984905` |
| 2026-12-27 21:49:56 | Evidence attached: Definition | C4 | A. Researcher (Author) | `5a0f98a371` |

The source PDFs are not part of this export. The hashes show that the record agrees with itself. To know that it is the record that was written, compare the head hash with one recorded somewhere else.
