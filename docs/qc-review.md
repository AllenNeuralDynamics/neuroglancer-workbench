# QC review: product direction and design

Status: proposal, 2026-12-03. Tracking: #34 (part of #3). The triage engine lives in its own repo,
[aind-qc-assist](https://github.com/AllenNeuralDynamics/aind-qc-assist) (see [Where the parts live](#where-the-parts-live)).

The workbench is a good viewer people *can* open. To be adopted across AIND it should sit in a workflow people
*must* do: deciding whether a processed imaging asset is good enough to use. This doc ranks the candidate features,
then designs the first one, **QC review with LLM triage**, through its first case: HCR tile seams.

## Who uses it and what blocks them

| User | Job | Friction today |
|---|---|---|
| Imaging and pipeline scientists (HCR, SmartSPIM, exaSPIM) | Decide whether a processed asset is good: stitching, registration, segmentation, spots | Hand-built links, eyeballing random places, verdicts that end up in Slack or nowhere |
| Analysts | Trust the data; pick cells and regions to analyse | Problems found late, mid-analysis (e.g. ROI labels, bad-alignment regions) |
| PIs and collaborators | See the data quickly | Long links, installs, not knowing where to look |
| Data managers | Know what has been QC'd and released | QC status is not recorded consistently |

Viewing is not the bottleneck; **recording judgments is**. Everyone looks; nothing they decide is kept with the data.

## Candidate features

| Feature | Value | Effort | Decision |
|---|---|---|---|
| **QC review with LLM triage** (this doc) | High: required work in every modality; durable, attributed verdicts | Medium: review tools, kits, sharing and login exist | **Build first** |
| Day-0 views: pipelines publish standard views and thumbnails at capture | High: every asset viewable on day 0; feeds the QC queue | Low: a capsule step, like hcr-neuroglancer-views | Build alongside |
| Neuroglancer ↔ notebooks: selected cells/regions to a DataFrame or capsule, results back as layers | High for analysts | Medium | Next |
| View library per dataset, with comments | Medium; social pull | Low–medium | Falls out of QC records |
| Cross-modal cell passport (ophys traces + HCR genes + rounds) | Very high for P3/coreg, narrow reach | Medium | Grow inside project packs |
| Chat link previews (thumbnail + summary; `/ng open …`) | Reach, little depth | Low | Quick win later |

AIND metadata already has a home for QC: `aind-data-schema`'s `QualityControl` holds `QCMetric`s with a
`reference` URL (a Neuroglancer view fits), a `status_history` with the evaluator's name (the app login), a `stage`
and `tags`, and `CurationMetric` for labels. The org's `aind-qc-portal` lists QC status. The plan is to integrate
with both rather than compete: the portal lists, the workbench is where people look and decide. **The pilot does
not write `quality_control.json`**; it keeps its records on scratch until the workflow is tested (see
[Rollout](#rollout)).

## Where the parts live

The triage runs offline and writes files; the app reads them and records people's verdicts. They share no code,
only a record format, so the engine is its own product, usable without the workbench (e.g. by the QC portal).

| Repo | Owns |
|---|---|
| [aind-qc-assist](https://github.com/AllenNeuralDynamics/aind-qc-assist) | Checks (units, evidence rendering, rules, rubrics, LLM judge), reference sets and calibration, the run [record format](https://github.com/AllenNeuralDynamics/aind-qc-assist/blob/main/docs/record-format.md), the overnight capsule |
| neuroglancer-workbench (this) | The Review tab: reads runs, shows the board, saves reviews |
| neuroglancer-workbench-packs | Drill-down recipes, e.g. `seam_overlap` in the `aind.hcr` kit |

Each run's `manifest.json` has a `schema_version`; a small sample run is used in both repos' tests.

## The workflow

```mermaid
flowchart LR
  A[Processed asset] --> E[Enumerate units<br>seam x round x z-samples]
  E --> R[Render crops<br>red/green overlaps]
  R --> G{Rules: enough signal?}
  G -- no --> U[Unjudgeable]
  G -- yes --> L[LLM judge<br>+ metrics]
  L --> B[Board: pass / ambiguous / fail / unjudgeable]
  U --> B
  B --> H[Human review in the app<br>thumbnails, then Neuroglancer in context]
  H --> S[Verdicts on scratch<br>later: QualityControl]
```

1. **Offline, overnight (a capsule).** Enumerate the units to judge, render a small image of each, apply cheap
   rules, ask the LLM to judge what is left, and publish everything to scratch.
2. **In the app, any time.** A board shows the units sorted into four categories. People confirm or change the
   verdicts, clicking through to Neuroglancer when the thumbnail isn't enough.

Pre-rendering is the right call, for three reasons: the LLM needs images anyway; a thumbnail grid browses in
milliseconds, where opening each place in Neuroglancer takes seconds; and the crops are a frozen record of what was
judged. Neuroglancer is for context, not for triage.

### Categories

| Category | Meaning | Who sets it |
|---|---|---|
| **Pass** | Seam aligned throughout | LLM (high confidence), metrics agree |
| **Ambiguous** | Can't tell, or the LLM and the metrics disagree | LLM, or the disagreement rule |
| **Fail** | Visible misalignment (doubled structures, offset edges) | LLM, metrics |
| **Unjudgeable** | Not enough signal to judge: empty overlap, outside tissue, very low SNR | Rules first (no LLM call); LLM may also say so |

Unjudgeable is decided by rules before any model call where possible (foreground fraction and SNR in the overlap),
so the model isn't asked to guess about empty crops.

## First case: HCR tile seams

**Unit.** One seam (left–right or top–bottom neighbour, or a corner) in one round, on the structural channel (a
kit setting; 405 in `hcr-stitching-qc`). A 5 × 5 grid has 20 + 20 edge seams and 16 corners, so 56 units per round.

**Through Z.** Each unit gets *n* z-samples (default 5, spread over the tissue's z-range, skipping empty planes).
They are judged together as one strip, so the human verdict is one decision per seam, not per plane. The LLM can
still name the z-sample where a problem starts.

**Images.** `hcr-stitching-qc` already reads only the overlap sub-volume from each tile's pyramid and composites
red = tile A, green = tile B (yellow = agreement) at nominal and solved transforms, with each seam's stitching
correlation (`pairwise_links.csv`) and solve displacement. The pilot reuses that code: a strip of *n* crops per
seam, at the transforms the fused volume actually used.

**Signals besides the image.** Stitching correlation and solve displacement per seam. When they disagree with the
LLM's verdict, the unit goes to Ambiguous.

**Neuroglancer in context.** Clicking a unit opens the two tiles as red and green layers at the seam centre and its
z-sample, with the same transforms as the crop, plus the fused volume (hidden) for the surroundings. This is a kit
recipe (`seam_overlap`), so it also works from the chat.

**Cost.** One call per seam strip: about 0.5k image tokens, a cached ~1.5k-token rubric and ~0.15k output. With
haiku (`llm.PRICES`) that is about $0.0002 per seam, under $0.10 for 5 rounds of a 5 × 5 grid; sonnet is about 20×
that. The model is a setting; the pilot compares haiku and sonnet on labelled seams before choosing.

### Is it too much work for people?

It doesn't have to be, if humans only see what needs them:

- **Fails and Ambiguous:** all reviewed.
- **Pass:** an audit sample (e.g. 10%, at least 5 per asset). Confirming the sample accepts the rest in one click;
  a wrong pass in the sample sends the whole Pass column back for review.
- **Unjudgeable:** a quick skim of the grid, to catch real data that the rules dropped.
- **Keyboard first:** `j`/`k` move, `1`–`4` set the category, `n` adds a note, `Enter` opens Neuroglancer.

For a typical asset that is a few dozen decisions, minutes rather than an hour of free-form browsing.

## In the app: the Review tab

- **Queue:** assets with a published triage and no completed review, by project and modality.
- **Board:** four columns of thumbnails (the z-strip per seam), sorted by LLM confidence, with the LLM's one-line
  reason, the metrics and the tile grid as a mini-map (seams coloured by category).
- **Detail:** the strip large, the reason, the metrics, buttons for the four categories, a note, and *Open in
  viewer*.
- **Records:** every change is saved with the reviewer's login name and time; nothing is overwritten.

## Records on scratch (pilot)

Runs follow aind-qc-assist's [record format](https://github.com/AllenNeuralDynamics/aind-qc-assist/blob/main/docs/record-format.md):

```
s3://aind-scratch-data/aind-qc-assist/runs/<asset>/<check>/<run_id>/
  manifest.json  units.parquet  judgments.jsonl  evidence/<unit>.png  reviews/<reviewer>.jsonl
```

The app appends to `reviews/` and never edits the rest. The final verdict per unit is the latest review covering
it, else the judge's, else the rule's. Writing from the VM needs scratch credentials (open question below); until
then the app keeps reviews in its cache and a capsule uploads them.

## Checks

Seams are the first instance of a general **check**, defined in aind-qc-assist; the drill-down recipe is kit content:

| Part | Seams (aind.hcr) | Later examples |
|---|---|---|
| Units | Adjacent tile pairs × rounds | R2R registration patches, segmentation tiles, spot-dense regions |
| Renderer | Red/green overlap strip | Checkerboard, mask outline over image |
| Rules | Foreground fraction, SNR | Cell density bounds |
| Rubric | What aligned and misaligned seams look like, with example crops | Per check |
| Recipe (packs repo) | `seam_overlap` | Per check |
| Metrics | Correlation, solve displacement | Registration residuals |

## Human labels and calibration

New checks should be backed by labelled examples before anyone trusts the LLM's Pass column:

- **Reference sets:** a few reviewers label the same units (pass / ambiguous / fail / unjudgeable). Majority
  labels, with agreement recorded, become the reference set for that check.
- **Measuring the judge:** agreement between LLM and reference (per category, Cohen's κ), and the Pass column's
  false-pass rate, which sets the audit sample size.
- **Rubric examples:** labelled crops become few-shot examples in the rubric.
- **Regression tests:** recorded model answers replay offline in the eval harness; live model runs happen only on
  purpose.

The pilot starts without a reference set. Its own human decisions are the first labels.

## Rollout

| Phase | Scope | Done when |
|---|---|---|
| 0 | This doc; the issue | Agreed |
| 1 | Offline triage for HCR seams on one asset: units, crops, rules, LLM, files on scratch | A full run on one processed HCR asset, reviewed by hand outside the app |
| 2 | Review tab: queue, board, detail, keyboard, open in viewer; reviews saved | A colleague reviews an asset on the VM |
| 3 | Calibration: a labelled reference set from 2–3 reviewers; model and threshold choice | Agreement and false-pass rate measured |
| 4 | Records to `QualityControl` (`QCMetric` per seam group, `reference` = view link) and the QC portal | Agreed with the metadata and portal owners |
| 5 | More checks (R2R registration, segmentation) and modalities (SmartSPIM, exaSPIM) | A second kit ships a check |

Metrics: share of new processed assets triaged within a day and reviewed within 7 days; median reviewer minutes per
asset; weekly reviewers and teams; LLM agreement and false-pass rate; failures caught before analysis.

## Risks and open questions

- **Identity:** login names aren't verified. Fine for the pilot; records in `QualityControl` will want GitHub org
  sign-in (oauth2-proxy at nginx).
- **Writes from the VM:** the VM has no scratch write credentials. Options: a scoped AWS user, or a capsule
  collecting reviews.
- **Which transforms:** fusion currently places tiles on the nominal grid (see `hcr-stitching-qc`). Crops must
  use what the fused volume used, and record it in the manifest.
- **Large volumes:** never scan whole volumes. Read overlap sub-volumes from a pyramid level, and sample z.
- **Overlap with the QC portal:** settle the split before phase 4.
- **Structural channel:** confirm the channel per round and dataset; it is a kit setting.