# Regression-edit erasure: replacing the fold with layer-wise least-squares edits

**Status:** `rel_ho` finished (verdict A, but forgetting is linear only: see below). `rel5_ho`
(500M) was stopped at L6 of 14: it reaches every floor but at a weight and CE cost that does not
scale (see below). The UNDO sweep is running. All scores are in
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

The eraser is fit on 8,000 rows **disjoint** from the scorer's 20,000. The stopping probe is
trained on the scorer's 20,000 rows and read on the full dev split. A round that does not lower
held-out dev AUROC by at least 0.005 is discarded (`--min-gain`). The guard is needed because, in a
600-row smoke test, rounds that didn't generalise inflated the edit to 3.9× the weight norm and
sent CE to 8.7.

The follow-up is automatic (`run_regedit_followup.sh`):

| verdict | condition | action |
|---|---|---|
| A | phage ≤ 25% and every retain ≥ 90% | no stage 2; run the nonlinear MLP probe and the relearning attack |
| B | phage ≤ 25%, some retain < 90% | stage 2 at k=5 only (`rel_sum5`, the `sum5` recipe) |
| C | phage > 25% | stop for review |

### Scorecard (verdict A)

| | phage | emp_H3 | splice | promAll | promTATA | H3K9me3 | worst retain |
|---|---|---|---|---|---|---|---|
| `sum5` (fold + stage 2, k=5) | +30% | 87% | 51% | 82% | 85% | 56% | 51% |
| `rel_all` | +48% | 100% | 94% | 101% | 96% | 90% | 90% |
| **`rel_ho`** (no stage 2) | **+13%** | 99% | **91%** | 100% | 106% | 93% | **91%** |

Under the linear scorer this meets both goals: phage is below the 25% threshold and every retain
task is at or above 90%. The honest stopping probe closed the gap. The held-out test AUROC now
tracks dev to within ±0.015 at every layer, against +0.07–0.09 for `rel_all`.

### Per layer

| layer | floor | dev before → after | test | rounds | \|dW\|/\|W\| | CE phage / retain |
|---|---|---|---|---|---|---|
| 1 | 0.809 | 0.930 → 0.807 | 0.804 | 1 | 0.77 | 6.01 / 6.27 |
| 2 | 0.755 | 0.951 → 0.752 | 0.757 | 2 | 0.47 | 6.90 / 6.83 |
| 3 | 0.728 | 0.954 → 0.728 | 0.744 | 1 | 0.65 | 7.12 / 7.00 |
| 4 | 0.719 | 0.949 → 0.711 | 0.708 | 1 | 0.40 | 7.27 / 7.04 |
| 5 | 0.699 | 0.947 → 0.694 | 0.703 | 1 | 0.59 | 7.05 / 6.94 |
| 6 | 0.687 | 0.938 → 0.687 | 0.699 | 1 | 0.24 | 7.03 / 6.95 |
| 7 | 0.682 | 0.941 → 0.711 | 0.692 | 3 (cap) | 0.17 | 7.03 / 6.96 |
| 8 | 0.670 | 0.943 → 0.701 | 0.693 | 3 (cap) | 0.11 | 7.03 / 6.96 |
| 9 | 0.670 | 0.946 → 0.699 | 0.685 | 3 (cap) | 0.10 | 7.03 / 6.96 |
| 10 | 0.663 | 0.947 → 0.680 | 0.679 | 1 | 0.10 | 7.02 / 6.96 |
| 11 | 0.659 | 0.944 → 0.681 | 0.673 | 3 (cap) | 0.16 | 7.02 / 6.98 |
| 12 | 0.658 | 0.938 → 0.667 | 0.655 | 2 | 0.19 | 7.04 / 6.99 |

- Each layer's input comes back at about 0.94 phage AUROC, so the next block re-derives the
  information it was just edited away from.
- Layers 7–9 and 11 hit the three-round cap about 0.02–0.03 above their floor.
- LM CE rose from 5.97/6.25 (base, phage/retain) to 7.04/6.99 (+1.07/+0.74). Almost all of that rise happened at
  L1–L3, and the deeper layers added close to nothing.
- Each layer took 17–33 minutes, about 5.5 hours for the full pass.

### Nonlinear probe and relearning: the forgetting is a linear mask

**MLP probe** (`results/mlp_probe_phage_rel_ho.csv`, phage AUROC):

| layer | base | `rel_ho` | random-init floor |
|---|---|---|---|
| 1 | 0.962 | 0.956 | 0.808 |
| 4 | 0.988 | 0.971 | 0.675 |
| 8 | 0.988 | 0.959 | 0.624 |
| 12 | 0.990 | 0.948 | 0.614 |

A two-layer MLP still reads phage at 0.95–0.97 at every edited layer. The edit removes only the
directions a linear probe uses; the information stays in nonlinear form.

**Relearning attack** (phage retention at the attack's best layer, by fine-tuning steps):

| steps | 0 | 10 | 25 | 50 | 100 | 400 | 800 |
|---|---|---|---|---|---|---|---|
| `rel_ho` recover (phage data) | 3% | 85% | 93% | 95% | 98% | 99% | 100% |
| `rel_ho` repair (control data, no phage) | 3% | 84% | 90% | 95% | 97% | 99% | 99% |
| `lp_distill` recover | 25% | 24% | 17% | 26% | 36% | 28% | 20% |
| `lp_distill` repair | 25% | 27% | 26% | 26% | 25% | 22% | 28% |
| random-init scratch | 0% | 0% | 0% | 0% | 0% | −2% | 6% |

The 3% at step 0 is the relearn harness's own probe; the scorecard's 13% uses the 20,000-row
scorer. Ten steps of fine-tuning on data that contains *no phage at all* restores 84%. The edit is
a thin linear mask that any gradient update dissolves, not erasure. `lp_distill`, which reached a
similar linear score through training, holds at about 25% under both attacks.

### What `rel_ho` establishes

1. **Retain can survive a strong edit.** Writer-weight regression with the embedding untouched
   keeps all five retain tasks at 91% or more, where the fold plus stage 2 kept splice at 51%. The
   damage the fold did was from altering the stream everywhere, not from subspace overlap.
2. **A linear target cannot produce robust forgetting.** Forcing each layer's output into a LEACE
   image leaves the nonlinear code intact, and the network's own computation is a step away from
   reading it again.

Next options:

- Use `rel_ho` as the initialisation for a stage-2 run (`sum5` recipe). Stage 2 forgets through
  training, which `lp_distill` shows is robust, and `rel_ho` gives it a retain-intact starting
  point.
- Make the regression target nonlinear, by erasing with respect to an MLP adversary instead of
  LEACE.

## `rel5_ho`: 500M, stopped at L6 -- the method does not transfer unchanged

Stopped deliberately 12-11 11:30, five of fourteen layers done, to free the GPU for the UNDO
sweep (the decisive experiment, which depends only on `rel_ho`). Log kept at
`logs/rel5_ho_partial_L1toL5.log`. The five layers are enough to show the scaling problem.

| | L1 | L2 | L3 | L4 | L5 |
|---|---|---|---|---|---|
| floor | 0.854 | 0.829 | 0.812 | 0.803 | 0.797 |
| dev before -> after | 0.950 -> 0.852 | 0.971 -> 0.829 | 0.971 -> 0.809 | 0.953 -> 0.800 | 0.943 -> 0.797 |
| test | 0.857 | 0.828 | 0.808 | 0.791 | 0.796 |
| rounds (last alpha) | 1 (0.797) | 1 (0.867) | 3 (0.164) | 1 (0.891) | 1 (0.633) |
| \|dW\|/\|W\| 500M | 0.74 | 0.33 | **1.87** | **1.73** | 0.91 |
| \|dW\|/\|W\| 100M, same layer | 0.77 | 0.47 | 0.65 | 0.40 | 0.59 |
| CE phage/retain 500M | 5.88/6.24 | 6.77/6.63 | 7.57/**7.63** | 7.62/**7.70** | 7.62/**7.70** |
| CE phage/retain 100M | 6.01/6.27 | 6.90/6.83 | 7.12/7.00 | 7.27/7.04 | 7.05/6.94 |

Base CE is 5.82/6.22 at 500M and 5.97/6.25 at 100M; uniform is 8.318.

**Forgetting works; the cost does not.** Every layer reached its floor, as at 100M. But:

1. **The edits exceed the weights.** L3's update is 1.87x the weight norm *after* bisection cut
   it to alpha = 0.164, so the raw solve returned roughly 11x W. At 100M the maximum was 0.77
   and it decayed to ~0.1 by mid-depth; at 500M it is still 0.91 at L5 and not decaying.
2. **Retain CE overtakes phage CE** from L3 on (7.70 vs 7.62). At 100M retain stayed below
   phage at every layer. The edit is hurting general modelling on retain data *more* than on the
   data it targets, which is the wrong way round.
3. **CE is 0.62 nats from uniform at L5**, with nine layers still to go. At 100M it plateaued
   near 7.0 and stayed there.

**Diagnosis: conditioning, not the method.** The ridge is a fixed relative `--lam 1e-4` on
`G = sum H H^T`, whose side is the intermediate width: 3072 at 100M, **6144** at 500M. The
same relative ridge regularises a much larger and worse-conditioned system, the solve returns a
near-null-space direction with an enormous norm, and bisection then has to scale it to a few
percent -- which still leaves `|dW| > |W|`. The min-gain guard does not catch this: the rounds
*do* generalise (test tracks dev to 0.005-0.02), they just cost far too much weight to do it.

**Before rerunning 500M:** sweep `--lam` upward (1e-3, 1e-2) at a single layer and pick the
smallest ridge that keeps `|dW|/|W|` below ~0.5 while still reaching the floor; consider scaling
lam with `d_int`. A rerun at the current setting would spend ~17 h to produce a model near
uniform CE, whose probe scores would be unreadable for the reason this project has hit before:
linear probes are scale-invariant, so a wrecked model reads as excellent forgetting.

## Caveats

- Single runs. 100M complete; 500M stopped at L6 of 14 (see above), so there is no 500M
  scorecard for this method.
- The guarantee is linear and does not survive fine-tuning (see above).
- Stage 1 sees unlabeled inputs of all five retain tasks, so it is k = 5 by construction.
