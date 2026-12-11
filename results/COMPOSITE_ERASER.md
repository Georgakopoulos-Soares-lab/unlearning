# Can subspace removal explain stage-1 damage? No.

`composite_eraser.py` → `probe_composite_<run>.csv`, `composite_eraser_layers.csv`,
`composite_eraser_summary.csv`, `composite_eraser_retention.csv`.

## Method

The canonical fold only ever transforms the embedding as `E ← E Aᵀ`, so
`E_stage1 = E_base Mᵀ`, where `M` is the product of every fold's `A`. `M` was recovered by least
squares from the two embedding tables.

| stage 1 | fit residual | directions removed (σ < 0.01) | ‖M‖₂ |
|---|---|---|---|
| 100M `leace_prog_L0to3_inner` (22 folds) | 0.16% | 25 (matches logged rank 1+8+8+8) | 180 |
| 100M `leace_fold_L0` (stage 1 of `l0_splice`) | — | 1 | — |
| 500M `m5_fd_s0L1` | 0.18% | 4 | 54 |

Two versions of stage 1 are compared:

- **LINEAR:** `x → Mx` applied to the *base* model's features at every layer, with the blocks
  *not* re-run. This is pure subspace removal, the thing every earlier subspace analysis modelled.
- **ACTUAL:** the stage-1 model's own probes, where every block computes on the erased stream.

Both are scored exactly as `frontier_all.py` scores runs.

## Result

Retention, where 100% = base. For phage (the forget task), lower means more forgotten.

| | phage | emp_H3 | splice | promAll | promTATA | H3K9me3 |
|---|---|---|---|---|---|---|
| 100M L0–3, LINEAR | 100% | 100% | 99% | 100% | 98% | 102% |
| 100M L0–3, ACTUAL | **52%** | 88% | **53%** | 83% | 80% | **55%** |
| 100M L0-only, LINEAR | 100% | 100% | 100% | 101% | 100% | 100% |
| 100M L0-only, ACTUAL | 98% | 99% | 90% | 100% | 98% | 91% |
| 500M L0–1, LINEAR | 100% | 100% | 101% | 99% | 101% | 94% |

The ACTUAL 500M stage-1 checkpoint has not been scored yet; `run_offset_cancel.sh` scores it into
`FRONTIER_OC_STAGE1REF_500M.tsv`.

**1. Removing the subspace forgets nothing and damages nothing, at both scales.** After the 25
directions are removed, phage is still decodable at layers 1–12 at base AUROC (0.92–0.99). Only
layer 0 drops, from 0.89 to 0.68. The closed-form prediction agrees: the removed directions hold
1–2% of splice's target-whitened label signal, 1–4% of H3K9me3's, and under 1.5% of emp_H3's.

**2. Every effect of stage 1 is created by the blocks** computing on the altered stream. That
covers both the forgetting and the retain damage. Even the single rank-1 L0 fold costs splice 10%
in the actual model while removing that direction costs 0%.

**3. The directions stage 1 removes belong to the already-modified model.** In the base model
they carry almost no phage signal. This is why the inner refits do not converge: the model keeps
re-encoding phage in new directions.

**4. The constant shift does not explain which tasks suffer.** Every task's mean is shifted by
20–900× its variance under `M`, emp_H3 included (88% retained). The shift is a plausible reason
the blocks break, but it does not predict which tasks pay.

## A partial explanation of the per-task pattern: composition versus computation

The prediction below is the retention a task would have if only the base model's layer-0
(token-composition) information survived.

| | emp_H3 | promAll | promTATA | splice | H3K9me3 |
|---|---|---|---|---|---|
| 100M prediction (layer-0 info only) | 85% | 84% | 52% | 40% | 34% |
| 100M stage 1 actual | 88% | 83% | 80% | 53% | 55% |
| 100M `sum5` | 87% | 82% | 85% | 51% | 56% |
| 500M prediction (layer-0 info only) | 80% | 80% | 55% | 39% | 14% |
| 500M `m5_sum1` | 81% | 84% | 88% | 50% | 85% |
| 500M `m5_sum5` | 81% | 79% | 88% | 51% | 69% |

- **Where the prediction fits.** emp_H3, promAll and splice match at both scales. Tasks readable
  from composition survive; splice, which the blocks have to compute, does not, and stage 2 never
  brings it back.
- **Where it fails.** promTATA does much better than predicted at both scales, and H3K9me3 does at
  500M. So "composition survives, computation dies" is a partial account, not a complete one.
- **This fits `l0_splice`.** After the mild L0-only fold the blocks still work, and splice
  recovers fully (+103%).

## Consequences

- `task_subspace.py`, `eraser_collateral.py` and the overlap sections of
  `SUBSPACE_ALIGNMENT.md` / `ERASER_COLLATERAL.md` analyse an operation (subspace removal) that by
  itself does nothing measurable here. Their geometric conclusions still stand: phage and splice
  are orthogonal. But they cannot explain the ladder.
- The useful question is no longer *which directions* are erased but **how much the fold
  disrupts block computation** (‖M‖₂ = 54–180 and the constant shift are the candidate causes)
  and how to measure that disruption directly.

Caveats: single runs; 5 retain tasks per scale; best-layer refit AUROC is the only metric used.
