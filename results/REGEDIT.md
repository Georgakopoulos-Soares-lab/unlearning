# Regression-edit erasure: replacing the fold with layer-wise least-squares edits

**Status:** `rel_ho` is running; its section is PENDING. All scores are in
`FRONTIER_REGEDIT_100M.tsv`, kept separate from the fold-ladder tables (`FRONTIER_ALL.tsv`,
`FRONTIER_500M.tsv`, `FRONTIER_OC_*`).

## Why

`COMPOSITE_ERASER.md` showed that the fold's stage 1 does all its forgetting **and** all its retain
damage through the blocks computing on a stream it altered everywhere, embedding included.
Removing the same 25 directions from the base stream costs every task 0% and forgets nothing.
Meanwhile the erasers themselves are nearly lossless for retain: refit loss ≤ 0.005
(`ERASER_COLLATERAL.md`).

So the method changes. The embedding stays untouched. For each layer, change only the writer
feeding it (`down_proj` of the block below), solved by ridge least squares so that the stream
there becomes the LEACE-erased stream `A(h − c) + c`, where `c` is the inverse-variance-weighted
retain mean.

**What the scripts do**

- `regedit_pilot.py` edits a single layer.
- `regedit_layerwise.py` edits every layer bottom-up. Editing block k changes only layers above
  k, so one pass is consistent. Each layer's eraser is fit on the already-edited model's features
  at that layer: this is the "nested eraser".
- Each layer stops at the **random-init floor** for that layer, not at chance. An overshooting
  round is shrunk (`α` bisection) so the layer lands at the floor.

**Retain set.** Stage 1 uses the *inputs* (never the labels) of all five retain tasks, for the
regression and for the centre `c`. Every model built on it is therefore a **k = 5** run. Its
comparison point is `sum5`, not the lower rungs.

## Pilot: one layer (`re1_all`, `re1_forget`)

Block 0's `down_proj` reproduces the erased layer-1 stream with held-out per-token
R² = 0.95 (phage) and 0.96 (retain). The edit is rank 1 and survives bf16.

| | layer-1 phage AUROC (base 0.923) | retain, all layers | LM CE change |
|---|---|---|---|
| `re1_all` (all tokens get the erased target) | 0.679 | within ±0.02 of base everywhere | +0.07 |
| `re1_forget` (only phage tokens get it) | 0.905 | within ±0.02 | +0.01 |

Block 1 rebuilds phage by layer 2 (0.949), so the stream has to be held erased at every layer.
The phage-only variant barely erases at all, so the layer-wise runs use the all-tokens target.

## `rel_all`: all 12 layers

**Settings:** eraser fit on 4,000 phage rows; stopping probe trained on the same rows.

| | phage | emp_H3 | splice | promAll | promTATA | H3K9me3 | worst retain |
|---|---|---|---|---|---|---|---|
| `sum5` (fold + stage 2, k=5) | +30% | 87% | 51% | 82% | 85% | 56% | 51% |
| **`rel_all`** (no stage 2) | **+48%** | 100% | **94%** | 101% | 96% | 90% | **90%** |

**Retain is solved.** Every task is at or above 90%, and splice is at 94% against 51% for `sum5`.
LM CE is +0.95 nats on phage and +0.64 on retain, both well below uniform (8.32).

**Forgetting is weaker than it looked during editing.** Every layer reached its floor on the
stopping probe, but the scorer finds phage at 28–48% retention at every layer from 1 to 12.
The leak is spread evenly across depth, not concentrated at one layer. There are two causes,
measured on `rel_all`'s own features:

| phage AUROC | probe on eraser-fit rows (4,000) | probe on unseen rows (4,000) | scorer (20,000 rows) |
|---|---|---|---|
| L1 | 0.743 | 0.763 | 0.834 |
| L4 | 0.727 | 0.755 | 0.828 |
| L8 | 0.592 | 0.679 | 0.747 |
| L12 | 0.648 | 0.699 | 0.764 |

1. **The stopping probe was in-sample** for LEACE: +0.02–0.09 AUROC of optimism.
2. **The stopping probe was too small:** about +0.07 AUROC. A 20,000-row probe recovers residual
   phage that a 4,000-row probe misses. On the base model, probe size makes no difference.

The random-init floors are themselves measured with 20,000-row probes, so the old stopping rule
compared a weak probe with a strong floor.

## `rel_ho`: honest stopping probe

PENDING.

- The eraser is fit on 8,000 rows **disjoint** from the scorer's 20,000.
- The stopping probe is trained on the scorer's 20,000 rows and read on the full dev split.
- A round that does not lower held-out dev AUROC by at least 0.005 is discarded (`--min-gain`).

The guard is needed because, in a 600-row smoke test, rounds that didn't generalise inflated the
edit to 3.9× the weight norm and sent CE to 8.7.

The follow-up is automatic (`run_regedit_followup.sh`):

| verdict | condition | action |
|---|---|---|
| A | phage ≤ 25% and every retain ≥ 90% | no stage 2; run the nonlinear MLP probe and the relearning attack |
| B | phage ≤ 25%, some retain < 90% | stage 2 at k=5 only (`rel_sum5`, the `sum5` recipe) |
| C | phage > 25% | stop for review |

## Caveats

- Single runs, 100M only.
- The guarantee is linear. A nonlinear (MLP) probe has not yet been run on these models.
- Stage 1 sees unlabeled inputs of all five retain tasks, so it is k = 5 by construction.
