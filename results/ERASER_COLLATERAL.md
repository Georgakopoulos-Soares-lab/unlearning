# Collateral of the actual LEACE eraser: probe ground truth, displacement, corrected geometry

Supersedes the interpretive claims in `SUBSPACE_ALIGNMENT.md`, which used a pooled whitener that
is not the one `fit_leace` uses and measured only label-direction overlap.

- `eraser_collateral.py` → `eraser_collateral_100M.csv` (364 rows), `eraser_collateral_500M.csv`
  (420 rows). All layers, pretrained and random-init, n = 20000/task, 20 permutation nulls.
  Took 46 min (100M) and 78 min (500M).
- `eraser_collateral_foldform.py` → `eraser_collateral_foldform.csv`: the exact form baked in by
  `fold_all`, which is `x → Ax` with the μ offset dropped. Pretrained only.
- `summarize_collateral.py` prints the tables and draws `eraser_collateral.png`.

All Δ values are test macro-F1 changes. Tables average over layers ≥ 1 unless they say otherwise.

## What was measured

For each pair (forget eraser `f`, target task `t`, layer), the real `fit_leace(f)` eraser is applied
to `t`'s cached features, and two kinds of reader are tested:

| reader | meaning |
|---|---|
| **refit** | a new linear probe trained on the erased features: what information survives |
| **frozen** | the original probe on erased test features: what a reader that is *not retrained* sees. The downstream network is this kind of reader. |

Three erasers are compared:

| eraser | definition |
|---|---|
| **LEACE** | `x − P(x − μ_f)`, as `fit_leace` returns it, centred at the forget mean |
| **fold form** | `x − Px`, which is what `fold_all` actually applies (the offset is dropped) |
| **orth** | an orthogonal projector removing span(Σxz_f). It still satisfies `AΣxz_f = 0`, so linear erasure of `f` is still guaranteed. |
| **null** | LEACE fit on permuted forget labels. It has the same oblique form but points in an arbitrary direction. |

Corrected geometry:

- **`r2_loss_pred`** = ‖P_{W_tΣxz_f} W_tΣxz_t‖²_F / ‖W_tΣxz_t‖²_F, with both cross-covariances
  whitened by the **target's** covariance. For a refit least-squares reader this is exactly the
  fraction of explained variance the eraser removes.
- Each value is reported against its own permutation null, in both the pretrained and the
  random-init arms.
- A split-half noise ceiling gives a reliability `rel`, used to compute a disattenuated overlap.

The sanity checks pass: each eraser drives its own task to chance. Phage drops 0.93 → 0.51
(Δ −0.42/−0.44 at 100M/500M), and hvue drops by −0.165 at both scales.

## Result 1: no linear information is lost, so the corrected geometry is right and the effect is tiny

On retain tasks, the **refit** Δ is ≤ 0.005 in absolute value on average and ≤ 0.02 at the worst
single layer, everywhere. Erasing phage or hvue leaves every retain task fully linearly decodable.

The corrected geometry predicts exactly this:

| model | pair | r2_loss_pred | null | ratio | rel_f / rel_t |
|---|---|---|---|---|---|
| 100M | phage → splice | 0.0007 | 0.0008 | 1.1× | 0.998 / 0.69 |
| 500M | phage → splice | 0.0005 | 0.0004 | 1.5× | 0.998 / 0.55 |
| 100M | hvue → promAll | 0.0015 | 0.0003 | 2.1× | 0.96 / 0.88 |
| 500M | hvue → promAll | 0.0008 | 0.0002 | 1.9× | 0.96 / 0.78 |
| 100M | hvue → splice (the largest) | 0.0030 | 0.0005 | 3.8× | 0.96 / 0.69 |

- **The orthogonality is real, not noise.** Under target whitening, the forget directions are
  reliably estimated (rel_f ≈ 0.93–0.998 for every retain row). Even after disattenuation, the
  largest pretrained overlap at layers ≥ 1 is 0.005.
- **The hvue ↔ promAll pair from SUBSPACE_ALIGNMENT.md does not survive.** It was 17–18× its null
  under pooled whitening; under the correct whitening it is about 2× and explains 0.1% of
  variance. That earlier "falsifiable prediction" should be withdrawn.
- **The only non-trivial overlap is at layer 0** (the embedding). There, hvue → promAll is 0.057
  at 100M and 0.043 at 500M, and phage → promAll is 0.027 at 500M.

## Result 2: frozen readers are badly hurt, and the cause is a constant shift

The same erasers that preserve all retain information cause large drops for a **frozen** reader:

| model | forget → target | refit Δ | LEACE frozen Δ | **fold-form frozen Δ** | fold offset / target var |
|---|---|---|---|---|---|
| 100M | phage → splice | −0.001 | −0.112 | **−0.166** | 13.3 |
| 500M | phage → splice | +0.001 | −0.165 | **−0.168** | 2.8 |
| 100M | phage → emp_H3 | +0.002 | −0.140 | **−0.205** | 17.8 |
| 500M | phage → emp_H3 | +0.001 | −0.114 | **−0.136** | 3.0 |
| 100M | phage → promTATA | +0.005 | −0.156 | **−0.208** | 13.8 |
| 100M | hvue → splice | −0.001 | −0.030 | **−0.110** | 2.1 |
| 500M | hvue → splice | +0.000 | −0.029 | **−0.141** | 2.0 |
| 100M | hvue → H3K9me3 | −0.000 | −0.074 | **−0.149** | 3.2 |

The worst single layers are worse still. For phage → splice, the LEACE frozen Δ is −0.33 at L4
(100M) and −0.44 at L2 (500M). For phage → emp_H3 it is −0.54 at L4 (100M).

**The damage is mostly a constant shift, not a change of direction.** Splitting the displacement
`E‖x′ − x‖² / E‖x − μ_t‖²` into its two parts:

| part | LEACE (μ_f-centred) | fold form (`x → Ax`) |
|---|---|---|
| fluctuation (`disp_var`) | 0.03–0.07 | 0.01–0.07 |
| **constant offset** | phage: **0.2–4.3** · hvue: 0.001–0.11 | phage: **1–18** · hvue: **1.7–3.5** |

- **The cause is that `P` is oblique.** ‖P‖₂ is 13–19, against 1 for an orthogonal projector, so
  any mean difference along its action gets amplified. Under the fold form the offset is `P·μ_t`,
  and residual-stream means are large, so the offset is up to 18× the target's entire variance.
- **Constant offset predicts frozen damage better than the fluctuation does.** Across pretrained
  (pair, layer) rows, Spearman ρ with frozen Δ is 0.53 for the offset versus 0.34 for
  `disp_var` (LEACE). The geometric overlap `r2_loss_pred` gives 0.30.
- **Damage under the fold form does not depend on the forget task's geometry.** On every retain
  task, hvue's fold costs −0.03 to −0.15 even though hvue's direction is orthogonal to all of
  them. Arbitrary oblique erasers (null) also do damage: phage-null → promAll is −0.074 on
  average and −0.57 at L2 (100M).

The `leace_fold.py` docstring justifies dropping `(I − A)μ` because "a linear probe absorbs it
into its intercept". That is true for a **refit** probe, which is why refit Δ ≈ 0. It is not true
for the layers above the fold, which see the shift directly. RMSNorm does not subtract the mean,
so an offset 3–18× the signal variance dominates the normalisation and shrinks the signal
relative to it.

## Result 3: the orthogonal projector helps phage but hurts hvue, for the same reason

| model | forget | target | LEACE frozen Δ | orth frozen Δ | LEACE offset | orth offset |
|---|---|---|---|---|---|---|
| 100M | phage | splice | −0.112 | **−0.025** | 2.1 | 0.04 |
| 500M | phage | splice | −0.165 | **−0.012** | 2.2 | 0.02 |
| 100M | phage | emp_H3 | −0.140 | **−0.023** | 1.8 | 0.05 |
| 100M | hvue | H3K9me3 | −0.074 | **−0.177** | 0.11 | 0.53 |
| 500M | hvue | splice | −0.029 | **−0.086** | 0.03 | 0.28 |

(Offsets are each pair's constant offset divided by target variance, averaged over layers ≥ 1.)

The orthogonal eraser erases just as well: forget refit Δ is −0.42/−0.43 for phage and −0.165
for hvue, identical to LEACE. For phage it cuts frozen collateral on splice by 4–14×. For hvue it
makes collateral worse. In both cases the change in frozen damage tracks the change in the
constant offset. Neither eraser is uniformly better. **What matters is the offset an eraser
imposes on the retain distributions.**

## Result 4: the random-init comparison is noise-limited

- Normalised by its own null, random-init overlap is somewhat higher than pretrained (2–28× vs
  0.2–6×). So the direction of the old "pretraining disentangles" claim holds.
- But random-init reliabilities are low: rel_t is 0.01–0.41, and hvue's rel_f is about 0.1. Its
  disattenuated values (0.3–0.86) are therefore unstable and should not be read.
- The "−10× / −39×" headlines in SUBSPACE_ALIGNMENT.md came from comparing raw overlaps that sit
  on different nulls. They should not be quoted.
- Random-init frozen damage is about zero, because its ‖P‖₂ is only about 2.4 and its
  displacement is about 0.002.

## What this changes

1. **"Splice collateral is not a label-geometry problem" is now well supported.** Phage's erasure
   direction is reliably orthogonal to splice, and refit splice is untouched at every layer and
   both scales.
2. **The mechanism is identified: a large constant shift caused by the oblique projector, made
   worse by dropping μ in the fold.** This is more specific than "untargeted weight
   perturbation" (WEIGHT_ALIGNMENT.md), and consistent with it: ‖P‖₂ ≈ 13–19 is the same
   amplification seen there as ρ = 0.28–0.63.
3. **Highest-value fix: cancel the offset in the fold.** Candidates, cheapest first:
   - add the offset back as a bias where one can be added (the writers have no bias, so this
     needs a new bias parameter or an absorbed constant);
   - fit the eraser so `Pμ_t ≈ 0` for the retain distributions, i.e. constrain P's row space to
     be orthogonal to the retain means;
   - choose, per task, between LEACE and orth by whichever has the smaller retain offset.

   Measuring a candidate costs minutes with `eraser_collateral_foldform.py`.
4. **Withdraw:** the hvue ↔ promAll prediction, and the raw-overlap pretrained-vs-random-init
   ratios.

## Caveats

- **A frozen linear probe at the erased layer is a proxy for the layers above it.** It shows
  sensitivity to the shift, not the end-to-end ladder loss. The fold's layer-L>0 inexactness and
  the inner refits are not modelled.
- **Everything is on base-model features** and so describes the first fold only.
- **Frozen Δ is noisy per layer** (for example phage-null → promAll is −0.57 at one layer).
  Layer-averaged tables are more reliable than worst-layer rows.
- **hvue is 5% positive**, so its macro-F1 baseline is low (about 0.61–0.67). Its self-erasure Δ
  of −0.165 is a drop to chance.
- **The null eraser uses one permutation**, so null-eraser Δ values are single draws.
