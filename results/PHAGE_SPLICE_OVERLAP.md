# Phage ↔ splice overlap, before and after the REGEDIT ladder

Answers experiment 1 of the two proposed. Experiment 2 (splice as the only retain anchor) is
queued as `rel_ho_sp` behind the running `rel_ho_gc`.

Source: `task_subspace.py --tags rel_ho GenomeOcean-100M` → `results/subspace_rel_ho.csv`
(130 rows, CPU, 37 s). Metric and null are unchanged from `SUBSPACE_ALIGNMENT.md`:
`captured = ‖U_fᵀU_r‖_F² / r_r` under one pooled whitener, splice treated as rank 2 (3-class),
with a 20-rep label-permutation null per row. Read `ratio` and `z`, never the raw number.

## Already on file

`SUBSPACE_ALIGNMENT.md` had measured this on **base-model** features at both scales. Phage↔splice
was the least aligned pair in the whole study — **below** its own permutation null:

| | captured | null | ratio | z |
|---|---|---|---|---|
| 100M | 0.0001 | 0.0005 | 0.26× | −0.8 |
| 500M | 0.0000 | 0.0002 | 0.15× | −0.9 |

Its caveat was that this predicts the *first* layer's collateral only: REGEDIT walks layer by
layer, so the geometry moves underneath it. That is what the new run closes.

## New: the same measurement on the edited checkpoint

Mean over layers 1–12, phage as forget:

| retain | base ratio | base z | `rel_ho` ratio | `rel_ho` z |
|---|---|---|---|---|
| **splice** | **0.16×** | **−0.80** | **1.21×** | **+0.28** |
| emp_H3 | 0.59× | −0.02 | 0.53× | −0.27 |
| prom_300_all | 0.09× | −0.62 | 0.46× | −0.17 |
| prom_300_tata | 0.89× | −0.42 | 1.70× | +0.67 |
| nt_H3K9me3 | 1.33× | −0.23 | 1.27× | +0.31 |

Per-layer phage→splice on the edited model, largest value 0.0016 at L1:

```
L1 .0016  L2 .0009  L3 .0009  L4 .0012  L5 .0011  L6 .0007
L7 .0006  L8 .0003  L9 .0010  L10 .0004  L11 .0010  L12 .0006
```

**No retain task exceeds |z| = 0.7 after the ladder.** Overlap moves from *below* chance to *at*
chance, and never becomes real. There is no layer at which erasing phage requires touching
splice's subspace.

## The caveat that limits how hard this can be pushed

The edit removed almost all of phage's linear signal — top singular value of `W Σ_xz`:

```
base     0.748 0.934 1.104 1.203 1.221 1.289 1.348 1.367 1.387 1.395 1.407 1.407
rel_ho   0.234 0.195 0.253 0.242 0.236 0.239 0.260 0.250 0.243 0.224 0.215 0.229
```

A 6× drop, which is the ladder working. But `U_f` is then estimated from a nearly dead direction,
so it is mostly noise, and a noise direction overlaps *everything* at roughly chance. **The drift
from −0.8 to +0.28 is therefore expected regardless of the truth, and is not evidence of newly
created overlap.** The load-bearing result remains the base-model one, where phage's direction was
well estimated (σ ≈ 1.4) and still sat below chance against splice.

## What it implies for experiment 2

Splice damage in the phage ladder is **not** geometric necessity — phage's erasure subspace does
not overlap splice's at any depth, before or after editing. So `rel_ho`'s splice at 0.9127, the
binding constraint with 0.013 of headroom, has to come from the mechanics of the edit rather than
from a shared direction.

That makes `rel_ho_sp` a sharp test. Dropping the other four anchors relaxes the solve — it stops
holding their pooled centres and stops accumulating their token statistics into `G`. The geometry
predicts this buys extra forgetting at little splice cost. If instead splice-only buys a *lot*,
the binding channel was never the label subspace but the shared token statistics in `G`, and that
would redirect the work: the fix would be to condition `G` better, not to drop retain tasks.

Note the protocol: only anchored tasks must clear 0.90, so read **splice**, not `retain_min`, as
`rel_ho_sp`'s verdict. The other four are expected to drop and are scored but unprotected.
