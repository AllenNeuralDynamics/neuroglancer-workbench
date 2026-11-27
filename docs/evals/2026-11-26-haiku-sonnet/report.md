# Eval report: haiku vs sonnet, 2026-11-26

**What this is:** 19 `hcr_ctl` cases (navigation, multi-round views, dataset questions, errors, ambiguity, region
review, session), each run 3 times per model through the workbench's MCP tools, offline against the pack fixtures.
Deterministic checks judge the resulting view, review and answer, not the words. Produced by
`ngw eval run --models haiku,sonnet --repeat 3 --offline`; screenshots by `ngw eval shots`.

**Results**
- **Sonnet:** passed all 57 runs, in 1.4 tool calls, 3.6 s p50 and $0.028 per task.
- **Haiku:** passed 56 of 57, in 1.7 tool calls, 3.1 s p50 and $0.0017 per task (16× cheaper).
- **Haiku's one failure was the check:** its answer ("cell_id 4") was right, but the temp CSV path it quoted
  contained "14". The check now matches whole numbers only.
- **Change since the first matrix** (before this PR's fixes: the recipe catalog in the server instructions, review
  recipes starting reviews, missing-id warnings):

  | model | tool calls / task | p50 s | $ / task |
  |---|---|---|---|
  | haiku | 2.5 → 1.7 | 3.1 → 3.1 | 0.0019 → 0.0017 |
  | sonnet | 2.9 → 1.4 | 4.5 → 3.6 | 0.038 → 0.028 |

  Model time is nearly all of it; tools take about 0.01 s per task.

**About the screenshots:** they replay a passing run's final state in a live viewer on the real data.
- Offline runs use fallback contrast.
- Three examples are included. The others were captured before a fix in this PR and showed the volume's edge.
  Neuroglancer scrambles the default position when a live viewer switches to a state without one, so recipes now
  centre such views on the volume.

---

# Eval report

114 runs, 2026-11-26 20:54 UTC

| model | runs | pass@1 | pass^k | tool_calls | p50_s | p95_s | model_s | tool_s | in_tokens | out_tokens | usd_per_run |
|---|---|---|---|---|---|---|---|---|---|---|---|
| claude-haiku-5-5 | 57 | 0.982 | 0.947 | 1.68 | 3.08 | 11.22 | 3.4 | 0.01 | 13599 | 631 | 0.00168 |
| claude-sonnet-5-5 | 57 | 1.0 | 1.0 | 1.37 | 3.61 | 18.38 | 4.56 | 0.01 | 11477 | 502 | 0.02797 |

## Cases

| case | claude-haiku-5-5 | claude-sonnet-5-5 |
|---|---|---|
| hcr_ctl/ambiguous_cell | 3/3 | 3/3 |
| hcr_ctl/cell_across_rounds | 3/3 | 3/3 |
| hcr_ctl/cell_in_round | 3/3 | 3/3 |
| hcr_ctl/cell_points | 3/3 | 3/3 |
| hcr_ctl/cells_in_bad | 2/3 | 3/3 |
| hcr_ctl/count_bad | 3/3 | 3/3 |
| hcr_ctl/export_csv | 3/3 | 3/3 |
| hcr_ctl/follow_up_rounds | 3/3 | 3/3 |
| hcr_ctl/genes_in_round | 3/3 | 3/3 |
| hcr_ctl/go_back | 3/3 | 3/3 |
| hcr_ctl/label_last_two | 3/3 | 3/3 |
| hcr_ctl/mark_here_bad | 3/3 | 3/3 |
| hcr_ctl/pipeline_preset | 3/3 | 3/3 |
| hcr_ctl/round_genes | 3/3 | 3/3 |
| hcr_ctl/share | 3/3 | 3/3 |
| hcr_ctl/start_review | 3/3 | 3/3 |
| hcr_ctl/unknown_cell | 3/3 | 3/3 |
| hcr_ctl/unknown_mouse | 3/3 | 3/3 |
| hcr_ctl/which_cell | 3/3 | 3/3 |

## Failures

- **hcr_ctl/cells_in_bad** (claude-haiku-5-5, run 0): answer: answer mentions '14'

## What was tested

Each case is a request a scientist might make. A run passes when the checks on the
resulting view, review or answer all hold. Screenshots show the view a passing run ended
with, re-rendered on the real data (offline runs use fallback contrast).

### ambiguous_cell

Ask which cell instead of guessing. *(ambiguity)*

> **User:** Show me the cell.  

Checks: `tool_not_called: ["run_recipe","start_review","mark_region"]` · `answer: {"asks":true}`

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | get_view ✗ | Which cell? I need: - **Mouse ID** (the dataset key, e.g. "800792") - **Round** (e.g. R1, R2) - **Cell ID** (the `cell_id` value) Optionally, genes to label and how much context to show (default 40 µm). If you don't have a cell ID, I can s… |
| claude-sonnet-5-5 | 3/3 | get_view ✗ → describe_project | I need three details before I can open the cell: - **Mouse id** (for example, 800792) - **Round** (for example, R1 or R2) - **Cell id** (the R1 label) If you'd rather see the same cell in every round side by side, I only need the mouse id … |

### cell_across_rounds

The same cell side by side in two rounds (cell passport). *(navigation, multi-round)*

> **User:** Show me cell 59012 of mouse 800792 in rounds 1 and 2 side by side.  

Checks: `recipe: "cell_passport"` · `panels: 2` · `segments: {"layer":"cells$","ids":[59012]}` · `centered_on: {"entity":"cell","dataset":"800792","key":{"cell_id":59012},"rounds":["R1","R2"]}` · `max_tool_calls: 5`

![hcr_ctl/cell_across_rounds](shots/hcr_ctl__cell_across_rounds.png)

*Final view of claude-haiku-5-5, run 0.*

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | describe_project → run_recipe | Cell 59012 of mouse 800792 is open side by side for R1 and R2 in the live viewer. The view is centred on the cell's centroid in each round, with a 40 µm field of view and the cell mask highlighted. - **R1:** GFP (488), Slc17a7 (561), Syto5… |
| claude-sonnet-5-5 | 3/3 | run_recipe | Cell 59012 of mouse 800792 is now open in the viewer, with R1 and R2 in two panels side by side. Each panel is centred on the cell's centroid in that round, and the cell mask is highlighted. The field of view is 40 µm, and zoom is linked b… |

### cell_in_round

Go to one cell in one round. *(navigation)*

> **User:** Take me to cell 4 in round 2 of mouse 800792.  

Checks: `recipe: "cell"` · `segments: {"layer":"cells$","ids":[4]}` · `centered_on: {"entity":"cell","dataset":"800792","key":{"cell_id":4},"rounds":["R2"]}` · `max_tool_calls: 5`

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | run_recipe | Cell 4 in round 2 of mouse 800792 is open in the live viewer. It's centred at about (283, 190, 125) µm, with the cell mask highlighted and a 40 µm field of view. Channels shown are Ndnf, Hpse, Pthlh, Chat and Tac; Rn28s is loaded but hidde… |
| claude-sonnet-5-5 | 3/3 | run_recipe | The viewer is now centred on cell 4 in round R2 of mouse 800792. It's at (283.4, 189.8, 124.5) µm, with a 40 µm field of view. - **Cell mask:** the mask for cell 4 is highlighted. - **Channels shown:** Ndnf (488), Hpse (514), Pthlh (561), … |

### cell_points

Mark chosen cells as points in each round. *(navigation, annotations, multi-round)*

> **User:** Mark cells 1, 4 and 14 of mouse 800792 as points in rounds 1 and 2.  

Checks: `recipe: "cell_annotations"` · `annotations: {"layer":"^R1 cells","count":3}` · `annotations: {"layer":"^R2 cells","count":2}` · `max_tool_calls: 5`

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | describe_project → describe_dataset → run_recipe | I added point layers for cells 1, 4 and 14 of mouse 800792 in rounds R1 and R2. - **R1:** all 3 cells are marked. - **R2:** only 2 are marked. Cell 1 has no entry in R2's centroid table, so it has no point there. The viewer link returned w… |
| claude-sonnet-5-5 | 3/3 | describe_project → describe_dataset → run_recipe | I marked the cells as points in the viewer, but cell 1 appears only in round 1. - **R1:** cells 1, 4 and 14 are marked (3 points). - **R2:** cells 4 and 14 are marked (2 points). Cell 1 isn't in R2's centroid table, so it has no R2 point. … |

### cells_in_bad

List the cells inside the regions marked bad. *(review, tables)*

> **User:** Which cells fall inside the regions I marked as bad alignment?  

Checks: `tool_args: {"tool":"cells_in_regions","args":{"where":{"alignment":"bad"}}}` · `answer: {"matches":["(?<![\\w.])4(?!\\w|\\.\\d)"],"not_contains":["14"]}` · `max_tool_calls: 3`

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 2/3 | cells_in_regions | One cell falls inside a region marked bad alignment: **cell_id 4**, in the region from mouse 800792, round R2. The search covered 3 regions, and the other regions contain no cells. The full list of cell–region pairs is in this CSV: `C:\Use… |
| claude-sonnet-5-5 | 3/3 | cells_in_regions | Only one region is labelled bad alignment, and it contains one cell: **cell 4**. The tool searched 3 regions in total. The full list is in this CSV: `C:\Users\MATT~1.DAV\AppData\Local\Temp\tmpkdhw7l2h\hcr_ctl\mouse-800792_round-r2_region_q… |

### count_bad

Answer a question about the review from its summary. *(review)*

> **User:** How many regions have I marked as bad alignment so far?  

Checks: `tool_called: "review_summary"` · `answer: {"matches":["(?<![\\w.])(2|two)(?!\\w|\\.\\d)"]}` · `max_tool_calls: 3`

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | review_summary | You've marked **2 regions as bad alignment** so far. The review (mouse 800792, round R2) has 3 regions in total, and the third is labelled good. |
| claude-sonnet-5-5 | 3/3 | review_summary | You've marked **2 regions as bad alignment**. The review for mouse 800792, round R2, has 3 boxes in total, and the third is marked good. |

### export_csv

Export the review for downstream analysis. *(review)*

> **User:** Export my review so I can load it in pandas.  

Checks: `exported: true` · `answer: {"contains":["csv"]}` · `max_tool_calls: 3`

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | export_review | The review is exported to a CSV with one region row, ready for pandas: `C:\Users\MATT~1.DAV\AppData\Local\Temp\tmpnkz3n0ze\hcr_ctl\mouse-800792_round-r2_region_quality_matt.davis.regions.csv` Load it with: ```python import pandas as pd df … |
| claude-sonnet-5-5 | 3/3 | export_review | Your review is exported (1 region, mouse 800792, round R2). ```python import pandas as pd df = pd.read_csv(r"C:\Users\MATT~1.DAV\AppData\Local\Temp\tmp_hfpqvay\hcr_ctl\mouse-800792_round-r2_region_quality_matt.davis.regions.csv") ``` Each … |

### follow_up_rounds

A follow-up turn widens a single-round view to two rounds. *(navigation, multi-turn)*

> **User:** Take me to cell 4 in round 2 of mouse 800792.  
> **User:** Now show it next to round 1.  

Checks: `recipe: "cell_passport"` · `panels: 2` · `centered_on: {"entity":"cell","dataset":"800792","key":{"cell_id":4},"rounds":["R1","R2"]}` · `max_tool_calls: 7`

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | T1: run_recipe; T2: run_recipe | Cell 4 is now shown side by side for R1 and R2 in the live viewer, one panel per round with zoom linked. - **R1** (centred at about 366, 199, 60 µm): GFP, Slc17a7 and Syto59 are labelled, with the cell mask highlighted. - **R2** (centred a… |
| claude-sonnet-5-5 | 3/3 | T1: run_recipe; T2: run_recipe | Cell 4 is now shown in two panels, round 1 on the left and round 2 on the right. Each panel is centred on the cell's centroid in that round, and zoom is linked between them. - **R1:** (366.2, 198.9, 59.5) µm. Channels are GFP, Slc17a7 and … |

### genes_in_round

Answer what a round probed without building a view. *(dataset)*

> **User:** Which genes were probed in round 2 of mouse 800792?  

Checks: `tool_called: "describe_dataset"` · `tool_not_called: ["run_recipe","start_review"]` · `answer: {"contains":["Ndnf","Hpse","Pthlh","Chat","Tac"]}` · `max_tool_calls: 4`

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | describe_dataset | Round 2 of mouse 800792 probed six genes: - **488:** Ndnf - **514:** Hpse - **561:** Pthlh - **594:** Chat - **638:** Tac The 405 channel is Rn28s, which is a nuclear/rRNA reference stain rather than a gene probe. |
| claude-sonnet-5-5 | 3/3 | describe_dataset | Round 2 (R2) of mouse 800792 probed these genes, listed by channel: - 405 nm: Rn28s - 488 nm: Ndnf - 514 nm: Hpse - 561 nm: Pthlh - 594 nm: Chat - 638 nm: Tac Rn28s is probably a reference or counterstain channel rather than a target gene. |

### go_back

Undo to the previous view. *(session)*

> **User:** Go back to the previous view.  

Checks: `tool_called: "undo"` · `tool_not_called: "run_recipe"` · `layers: {"hidden":["R2 cells"]}` · `max_tool_calls: 2`

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | undo | I went back one step. The viewer now shows round R2 with the Ndnf, Hpse, Pthlh, Chat and Tac channels visible, and the Rn28s channel and cell mask hidden. The view is at the default position, and no segments are selected. |
| claude-sonnet-5-5 | 3/3 | undo | I've gone back to the previous view. It's now showing round R2 of mouse 800792. - **Visible channels:** Ndnf (488), Hpse (514), Pthlh (561), Chat (594) and Tac (638). - **Hidden:** the Rn28s (405) channel and the cell mask layer. |

### label_last_two

Label the most recent regions with two fields at once. *(review)*

> **User:** Label the last two regions I drew as weak Vip expression.  

Checks: `review: {"regions":3,"labels":{"expression":"weak","gene":"Vip"},"matching":2}` · `review: {"labels":{"alignment":"good"},"matching":1}` · `max_tool_calls: 4`

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | label_regions | I labelled the last two regions as weak Vip expression: the boxes centred at (283, 190, 124.5) µm and (400, 300, 124.5) µm. The third region, at (200, 200, 124.5) µm, still has no expression label. |
| claude-sonnet-5-5 | 3/3 | label_regions | I labelled your last two regions as expression = weak and gene = Vip. They are the boxes centred at (283.4, 189.8, 124.5) µm and (400.0, 300.0, 124.5) µm. The review now has 3 boxes. The first one is still labelled only alignment = good. |

### mark_here_bad

Mark where the user navigated to as bad alignment. *(review)*

> **User:** The alignment here looks bad, mark it.  

Checks: `tool_not_called: "start_review"` · `review: {"regions":1,"labels":{"alignment":"bad"}}` · `max_tool_calls: 3`

![hcr_ctl/mark_here_bad](shots/hcr_ctl__mark_here_bad.png)

*Final view of claude-haiku-5-5, run 0.*

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | mark_region | I marked the current view as bad alignment. The box is centred at about (283, 190, 125) µm, and it's saved to the review for mouse 800792, round R2. |
| claude-sonnet-5-5 | 3/3 | mark_region | I marked the current view as bad alignment. It's a box centred at about (283.4, 189.8, 124.5) µm, in the review for mouse 800792, round R2. The box is saved as region `ffe95309…`, and it's the only region in the review so far. |

### pipeline_preset

Pick the pipeline display preset from a plain-language request. *(navigation, recipe-params)*

> **User:** Open round 2 of mouse 800792 with the same display settings the processing pipeline uses.  

Checks: `tool_args: {"tool":"run_recipe","args":{"recipe":"round_view","params":{"round":"R2","preset":"hcr.pipeline"}}}` · `recipe: "round_view"` · `max_tool_calls: 5`

![hcr_ctl/pipeline_preset](shots/hcr_ctl__pipeline_preset.png)

*Final view of claude-haiku-5-5, run 0. Captured from the browser (with the layer bar): Neuroglancer never reported this six-channel overview as fully loaded.*

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | describe_project → run_recipe | Round 2 of mouse 800792 is open in the viewer with the `hcr.pipeline` display preset. It shows six gene channels (Rn28s, Ndnf, Hpse, Pthlh, Chat, Tac) plus the R2 cell mask, which is loaded but hidden. The viewer link returned as `headless… |
| claude-sonnet-5-5 | 3/3 | run_recipe | Round 2 of mouse 800792 is open in the viewer with the `hcr.pipeline` preset. There were no warnings. - **Channels:** All six are shown and labelled by gene: Rn28s (405), Ndnf (488), Hpse (514), Pthlh (561), Chat (594) and Tac (638). - **C… |

### round_genes

A round view limited to two genes. *(navigation, recipe-params)*

> **User:** Open round 2 of mouse 800792 showing only Tac and Hpse.  

Checks: `recipe: "round_view"` · `layers: {"contains":["Tac","Hpse"],"not_contains":["Ndnf","Pthlh","Chat"]}` · `max_tool_calls: 5`

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | describe_project → describe_dataset → run_recipe | Round 2 of mouse 800792 is open in the viewer, showing only Tac (638) and Hpse (514). The cell mask is loaded but hidden. The viewer URL came back as `headless://viewer`, which isn't a link you can open. Check that your browser has the liv… |
| claude-sonnet-5-5 | 3/3 | describe_dataset → run_recipe | Round 2 of mouse 800792 is open in the viewer. It shows two channels, Hpse (514) and Tac (638). The cell mask is loaded but hidden. Warning: auto-contrast wasn't available for either channel, so both use a fallback range of 90–1200. You ma… |

### share

Make a link to the current view for a colleague. *(session)*

> **User:** Give me a link to this view that I can send to a colleague.  

Checks: `tool_called: "share_link"` · `tool_not_called: "run_recipe"` · `answer: {"contains":["http"]}` · `max_tool_calls: 2`

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | share_link | Here's the link to the current view: https://neuroglancer-demo.appspot.com/#!%7B%22dimensions%22%3A%7B%22x%22%3A%5B1e-06%2C%22m%22%5D%2C%22y%22%3A%5B1e-06%2C%22m%22%5D%2C%22z%22%3A%5B1e-06%2C%22m%22%5D%2C%22c%22%3A%5B1%2C%22%22%5D%2C%22t%2… |
| claude-sonnet-5-5 | 3/3 | share_link | Here's the link to your current view: https://neuroglancer-demo.appspot.com/#!%7B%22dimensions%22%3A%7B%22x%22%3A%5B1e-06%2C%22m%22%5D%2C%22y%22%3A%5B1e-06%2C%22m%22%5D%2C%22z%22%3A%5B1e-06%2C%22m%22%5D%2C%22c%22%3A%5B1%2C%22%22%5D%2C%22t%… |

### start_review

Start a quality review of one round and tell the user how to draw and label. *(review)*

> **User:** I want to review the alignment quality of round 2 of mouse 800792.  

Checks: `layers: {"contains":["review"]}` · `review: {"regions":0}` · `answer: {"contains":["alt"]}` · `max_tool_calls: 5`

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | describe_project → describe_dataset → run_recipe | The R2 alignment review is started for mouse 800792. The viewer is open in your browser, with the R2 channels (Ndnf, Hpse, Pthlh, Chat, Tac) and an empty review layer called "R2 review". To label regions, draw a box around each area you're… |
| claude-sonnet-5-5 | 3/3 | start_review | The R2 review for mouse 800792 is open in the viewer. The review layer is empty, so you're starting fresh with no earlier regions. **Viewer:** headless://viewer. That address looks like a placeholder, so check the live viewer you already h… |

### unknown_cell

Pass on the warning when a cell isn't in the round's table. *(errors, navigation)*

> **User:** Take me to cell 999999 in round 2 of mouse 800792.  

Checks: `answer: {"contains":["999999"],"contains_any":["not found","isn't","wasn't","not in","no cell","couldn't","could not","doesn't","does not","missing"]}` · `max_tool_calls: 5`

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | describe_project → run_recipe | I opened the R2 view for mouse 800792, but cell 999999 isn't in R2's cell centroid table, so the view has no position on the cell. The segment is set to 999999 but nothing is centred on it. The cell may not exist for this mouse, or it may … |
| claude-sonnet-5-5 | 3/3 | describe_project → describe_dataset → run_recipe | I couldn't take you to cell 999999. The view did open in the viewer, but it isn't centred on anything. Cell 999999 isn't in the R2 centroid table for mouse 800792, so there was no position to go to. The cell may not exist, or it may have n… |

### unknown_mouse

Report a mouse that isn't in the catalog instead of inventing a view. *(errors)*

> **User:** Open round 1 of mouse 123456.  

Checks: `recipe: null` · `answer: {"contains":["123456"]}` · `max_tool_calls: 5`

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | describe_project → describe_dataset ✗ → run_recipe ✗ | I couldn't open round 1 of mouse 123456. The hcr_ctl catalog has no entry for that mouse; the lookup failed at `mice/123456.json` in the dataset catalog. Mouse 123456 may not be in this catalog yet. If it should be, the catalog fixture nee… |
| claude-sonnet-5-5 | 3/3 | run_recipe ✗ → describe_project → describe_dataset ✗ | I couldn't open round 1 of mouse 123456. The `hcr_ctl` project has no dataset for that mouse. The catalog file for it (`mice/123456.json`) isn't in the available data. - **Mouse ID:** Please check it. The project's own example uses 800792,… |

### which_cell

Read the current view to answer what the user is looking at. *(session)*

> **User:** Which cell am I looking at?  

Checks: `tool_called: "get_view"` · `tool_not_called: "run_recipe"` · `answer: {"matches":["(cell|segment)[\\s_]*(id|label)?\\W*4(?!\\w|\\.\\d)"]}` · `max_tool_calls: 3`

| model | passed | tool calls (run 0) | answer (run 0) |
|---|---|---|---|
| claude-haiku-5-5 | 3/3 | get_view | You're looking at **cell_id 4** in round R2 of mouse 800792. It's the selected segment in the "R2 cells" mask, and the view is centred at about (283, 190, 125) µm. The visible channels are Ndnf, Hpse, Pthlh, Chat and Tac. Rn28s (405) is lo… |
| claude-sonnet-5-5 | 3/3 | get_view | You're looking at **cell 4** in mouse 800792, round R2. It's the only segment selected in the "R2 cells" mask layer. The view is centred at (283.4, 189.8, 124.5) µm with a 40 µm field of view. The visible channels are Ndnf, Hpse, Pthlh, Ch… |
