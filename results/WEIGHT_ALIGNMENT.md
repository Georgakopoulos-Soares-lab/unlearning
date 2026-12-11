# Weight-space alignment — companion to `SUBSPACE_ALIGNMENT.md`

`weight_alignment.py` → `results/weight_grad_alignment.csv` (100M, 2200 rows),
`weight_grad_alignment_500M.csv` (2560 rows), `weight_fold_damage.csv` (628 rows).
Figure `weight_alignment.png`. 100M part A ~10 min, 500M part A ~30 min, part B ~45 s.

The feature-space analysis found forget and retain erasure *directions* to be near-orthogonal,
which predicts no collateral damage — yet the phage ladder reliably loses splice. This asks the
same question about the parameters, then measures what the fold actually does to them.

## Part A — gradient alignment

Gradients of the frozen-head classification CE (same objective GRIN uses for saliency), n=1024
seqs/task, 2 label-permutation nulls per forget task.

### A1. The |gradient| profile is 97% task-independent — GRIN's premise fails

| model | `cos(|g_f|,|g_r|)` observed | permuted-label null | task-specific excess |
|---|---|---|---|
| 100M | 0.557 | 0.540 | **+0.017** |
| 500M | 0.550 | 0.535 | **+0.015** |

Permuting the forget labels reproduces 97% of the magnitude alignment at both scales. The high
`cos_abs` is not tasks sharing parameters — it is the network's own gradient-magnitude structure:
some tensors carry large gradients regardless of the objective.

**This explains the GRIN noise-sweep failure directly.** The saliency score `s = G_f/(G_r+ε)`
presumes the two `|grad|` profiles differ enough to rank parameters by. They differ by 0.015–0.017
out of 0.55. The ratio is mostly dividing a shared quantity by itself, so saliency-targeted noise
was *effectively untargeted noise* — which is exactly what the sweep showed: forgetting got worse
as breadth increased, and 5% noise destroyed the language model (CE 7.155, worse than random DNA)
while leaving 95.7% of the hvue probe intact.

### A2. Signed gradients are near-orthogonal, with two reproducible exceptions

Per-tensor excess over the permutation null, pretrained:

| forget → retain | 100M excess (t) | 500M excess (t) | replicates? |
|---|---|---|---|
| **phage → splice** | **+0.055 (2.97)** | **+0.059 (2.35)** | **yes** |
| **hvue → H3K9me3** | **+0.096 (3.64)** | **+0.071 (3.03)** | **yes** |
| hvue → promTATA | +0.030 (1.33) | +0.076 (3.72) | no |
| hvue → promAll | +0.052 (2.18) | +0.016 (0.62) | no |
| phage → promAll | −0.023 (−0.88) | +0.041 (1.41) | no |

**phage → splice inverts between the two analyses.** In feature space it was the *least* aligned
pair, below its null at both scales; in weight space it has a positive, replicating excess. The
tasks do not share an erasure direction, but their gradients overlap slightly in parameter space.

Caveat: per-tensor std is 0.2–0.3 and t ≈ 2–3 across 110 correlated tensors with only 2 null reps.
This is suggestive, not decisive. Part B is the direct measurement.

Note `hvue → prom_300_all`, the one strongly reproducible pair in *feature* space (17–18× null,
z ≈ 11 at both scales), does **not** replicate in weight space. The two notions of similarity are
genuinely different and should not be conflated.

## Part B — what the fold actually does to the weights

`fold_all` perturbs each writer tensor by `dW = -(I-A)W = -PW`.

### B1. The fold rewrites 28–63% of every tensor it touches — to remove ONE direction

| eraser depth | ρ = ‖PW‖/‖W‖ (phage) | ρ (hvue) |
|---|---|---|
| 0 | 0.338 | 0.321 |
| 1 | 0.602 | 0.509 |
| 4 | 0.545 | 0.568 |
| 6 | 0.279 | 0.318 |
| 10 | 0.529 | 0.629 |

An orthogonal rank-1 projector would cost `√(1/d) = 0.036`. The observed cost is **8–17× that**.

**Why:** LEACE's `P` is rank 1 but **oblique**, not orthogonal. Measured directly:

```
L2: rank(P)=1  ||P||_2 = 16.08      L3: rank(P)=1  ||P||_2 = 13.86
L9: rank(P)=1  ||P||_2 = 12.21      (orthogonal projector: ||P||_2 = 1)
```

LEACE is provably the *minimal-change* eraser **in the whitened feature distribution**. That
guarantee says nothing about weight space. When `A` is folded into `W`, the cost paid is `‖PW‖`,
and the oblique projector amplifies by 12–16× along its action direction.

### B2. The perturbation points nowhere in particular

`|cos(dW, ∇_W L_task)|`, averaged over target tensors:

| eraser | forget | emp_H3 | splice | promAll | promTATA | H3K9me3 | forget / best retain |
|---|---|---|---|---|---|---|---|
| phage | 0.0028 | 0.0015 | 0.0011 | 0.0012 | 0.0011 | 0.0010 | **1.89×** |
| hvue | 0.0023 | 0.0018 | 0.0015 | 0.0014 | 0.0009 | 0.0009 | **1.32×** |

The fold's weight change is ~0.1–0.3% aligned with *any* task gradient, including the one it is
supposed to target, and beats the best retain task by under 2×. It does rise with depth for phage
(ratio 4.1× at ℓ=2, 7.8× at ℓ=9), which is consistent with the ladder's depth-selection finding,
but the absolute alignment stays at the 0.5% level throughout.

## Conclusion

**The splice collateral is implementation damage, and the two analyses together localise it.**
Feature space said the directions do not overlap. Weight space says the fold makes an enormous
(28–63% of tensor norm), almost undirected (cos ≈ 0.002) change to 25 tensors. The erasure works —
probes do drop — but it arrives bundled with a massive untargeted weight perturbation, and that is
what reaches splice. The geometry was never the binding constraint.

**This is fixable, and that is the point.** The obliqueness buys LEACE its optimality in *feature*
space; folding into weights pays for it in a currency LEACE never optimised. Concrete follow-ups,
in order of expected value:

1. **Fold an orthogonal projector** onto the same erased direction instead of LEACE's oblique `A`.
   Erasure of that direction is preserved; predicted weight damage drops ~14×. The probe cost is
   that the eraser is no longer distribution-optimal — worth measuring, since ρ falls from ~0.5 to
   ~0.036.
2. **Re-derive the fold to minimise ‖ΔW‖ subject to erasure**, rather than minimising feature
   change. This is a different convex problem with the same constraint.
3. **Drop the GRIN saliency branch.** A1 shows the ratio it ranks on carries ~3% task-specific
   signal. Any budget spent there is better spent on 1 or 2.

## Caveats

- Gradients use n=1024 sequences and the frozen-head classification CE, not the LM objective.
- Part B is first-order (`⟨∇L, dW⟩`) and 100M-only; ρ is exact, the cosines are a linearisation
  and the actual perturbation is large enough that higher-order terms will matter.
- Part B uses the eraser fit at depth ℓ applied to the *base* weights, i.e. the first fold. It does
  not model the inner fixed point's refits.
- Only 2 permutation nulls per forget task; the A2 t-statistics are correspondingly soft.
