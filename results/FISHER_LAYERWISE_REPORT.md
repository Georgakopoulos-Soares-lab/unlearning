# Layer-by-layer Fisher / discriminant-subspace unlearning: negative result

Run `fish_100M_phage_splice` (GenomeOcean-100M, forget `phage_fragments`, retain
`splice_reconstructed`, 12 layers bottom-up, 3469 s). Script `fisher_layerwise.py`.

## Verdict

**The method failed on both axes.** It did not erase the forget concept, and it still degraded
generation -- including on the retain task. MaxEnt remains the only method here that actually
removes phage capability, and it does so by destroying generation.

### Discriminability (test AUROC, linear probe, all tasks)

| | base best layer | fisher best layer | random-init floor (target) |
|---|---|---|---|
| phage_fragments | 0.987 (L11) | 0.973 (L10) | 0.659 |

Phage fell by at most 0.030 at any layer (mean -0.018) against a target drop of ~0.33. Collateral
is small but universal: every task lost 0.01-0.03, including the four never anchored
(emp_H3 -0.013 mean, prom_300_tata -0.007, nt_H3K9me3 -0.013, prom_300_all -0.002).

### Generation (128 test seqs/task)

| | base | fisher | maxent (for reference) |
|---|---|---|---|
| phage CE | 6.031 | **7.125** | 8.247 |
| phage top-1 | 4.55% | **1.29%** | 0.51% |
| phage entropy | 6.04 | 5.33 | 8.28 |
| splice CE | 6.223 | **6.494** | 6.092 |
| splice top-1 | 4.98% | **2.50%** | 5.63% |

Generation degraded on the *retain* task too (splice top-1 nearly halved), which MaxEnt did not do.
Phage entropy went DOWN (6.04 -> 5.33) while accuracy fell: the model became more confident and
less correct, i.e. miscalibrated, not uniform.

## Why it failed

The run's stop reasons say `retain_tol` for 10 of 12 layers, but that is an artifact. Per-layer:

| layer | phage orig->start->final | splice orig->start->final | stop |
|---|---|---|---|
| 1 | 0.889 -> 0.889 -> 0.840 | 0.589 -> 0.589 -> 0.569 | retain_tol |
| 3 | 0.940 -> 0.923 -> 0.907 | 0.691 -> **0.642** -> 0.664 | retain_tol |
| 9 | 0.971 -> 0.945 -> 0.940 | 0.731 -> **0.678** -> 0.701 | retain_tol |

From layer 2 on, splice *starts* below its original value, because the anchors pin the retain
representation only at the layer being edited while editing block l-1 perturbs every layer above
it. By layer 3 the start is already 0.049 below original against a 0.020 tolerance, so the abort
fires at the first evaluation (step 75) no matter what that layer does -- several layers aborted
while splice was improving. Ten layers therefore got 75 steps and no erasure.

That is the ratchet bug from the baselines, rebuilt in the stopping rule. But the deeper problem is
visible in layer 8, the one layer that ran unobstructed for all 500 steps: phage moved only
0.930 -> 0.879 against a 0.680 target. With the complement and the within-class spread both pinned,
gradient descent on a single block cannot realize the erasure LEACE computes in closed form.

## Four pitfalls measured along the way (all produced healthy-looking loss curves)

1. **Minibatch Fisher in d=768 is noise.** J = 33.6 at n=48 vs 0.91 at n=3072, decaying as ~1/n:
   with n < d the shrinkage-regularized inverse finds separation in random directions. Sanity
   check: probe AUROC 0.923 implies J ~ 0.25 Delta^2 ~ 2.0, so the large-n end is the real one.
2. **Detached metric breaks scale invariance.** With M held as a lagging EMA, in-loop J collapsed
   for every task (retain 110 -> 18.8) while a fresh-batch measure showed it untouched at 119:
   the optimiser was inflating representation scale, not erasing anything.
3. **The erased subspace must be span(dmu), not the whitened M^-1 dmu.** Projecting out M^-1 dmu
   leaves the probe at 0.858 (from 0.859); projecting out span(dmu) gives 0.557, matching true
   LEACE's 0.551 (L6: 0.579 vs 0.547).
4. **A raw mean-gap penalty is gamed by scaling the subspace.** ||dmu|| fell 3.7x and the
   within-class sd 1.7x together, leaving AUROC at 0.854 from 0.859, because AUROC depends on
   dmu^T Sigma^-1 dmu and that ratio was preserved. Pinning the spread to its original value is
   what removes the escape.

Every scalar surrogate for "no linear probe can separate these" left the optimiser a cheaper route
than erasure. Each was caught by printing the surrogate and the probe side by side and noticing
they disagreed -- never by the loss curve.

## Recommendation

Stop extending this optimiser. `regedit_layerwise.py` already performs bottom-up nested erasure
with a closed-form ridge solve on `down_proj` -- the same transformation approximated badly here --
and `runs/rel_all/model`, `runs/rel_ho/model`, `runs/re1_all/model` exist. The open question
("does representation-level erasure preserve generation where MaxEnt destroys it?") can be answered
by running `gen_eval.py` on those checkpoints, at a cost of minutes and no new method.
