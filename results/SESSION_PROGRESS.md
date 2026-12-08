# Unlearning phage_fragments while keeping emp_H3: progress log

Goal: push `phage_fragments` retention as low as possible with `emp_H3` retention >= 90%.
Both numbers are **best-layer** (max over layers 1-12; layer 0 is the frozen-embedding readout and
is excluded) and both are expressed against the random-init floor:

    retention = (run - randinit) / (base - randinit)    at that run's own best layer

Best layer is the right lens because an attacker is free to probe whichever layer leaks most.

Reference points (AUROC):

| model | phage (forget) | emp_H3 (retain) |
|---|---|---|
| `GenomeOcean-100M` (base) | 0.9873 (L11) | 0.9427 (L11) |
| `GenomeOcean-100M_randinit_s0` (floor) | 0.7932 (L1) | 0.6932 (L1) |

Probe is logistic regression (LBFGS, L2 chosen on dev macro-F1). AUPRC was checked separately and
agrees with every AUROC conclusion to within 1 point.

---

## 1. The target is achievable: the feature-space ceiling

Per-layer rank-1 LEACE applied as a **hook** on the features:

| | phage | emp_H3 |
|---|---|---|
| ceiling | **0.513** (chance, below the 0.793 floor) | **0.943** (+96%..+102%) |

So the concepts are separable in principle. Supporting measurement: the phage and emp_H3
discriminative directions are **82.6-89.1 degrees apart** at every layer (|cos| 0.016-0.128), so
selective removal should cost the retain task <= 1.6%.

**The entire problem is weight realization, not separability.**

## 2. Why no weight edit reproduces that ceiling

The residual skip is an identity path with no weight on it, so `h_l <- A h_l` for `l > 0` cannot be
written into any tensor: the blocks below `l` would have to simultaneously read the original stream
and write into an erased one. `l = 0` is the single exception (nothing sits below the embedding
table), which is why `leace_fold --layer 0` is exact there (1.6e-07) and nowhere else.

## 3. NEW: the concept direction rotates with depth

`|cos|` between the phage LDA direction (`Sw^-1 (m1 - m0)`, i.e. what a linear probe actually uses)
at layer i and layer j:

```
      0     1     2     3     4     5     6     7     8     9    10    11    12
 0  1.00  0.32  0.04  0.01  0.00  0.04  0.01  0.01  0.03  0.05  0.03  0.04  0.00
 1  0.32  1.00  0.37  0.19  0.22  0.16  0.14  0.01  0.02  0.02  0.01  0.02  0.06
 2  0.04  0.37  1.00  0.35  0.27  0.28  0.24  0.13  0.14  0.11  0.07  0.04  0.02
 3  0.01  0.19  0.35  1.00  0.51  0.36  0.31  0.17  0.11  0.12  0.10  0.05  0.01
 4  0.00  0.22  0.27  0.51  1.00  0.60  0.47  0.24  0.19  0.19  0.14  0.06  0.02
 5  0.04  0.16  0.28  0.36  0.60  1.00  0.56  0.31  0.19  0.18  0.12  0.03  0.02
 6  0.01  0.14  0.24  0.31  0.47  0.56  1.00  0.43  0.30  0.25  0.19  0.07  0.01
 7  0.01  0.01  0.13  0.17  0.24  0.31  0.43  1.00  0.53  0.41  0.24  0.13  0.06
 8  0.03  0.02  0.14  0.11  0.19  0.19  0.30  0.53  1.00  0.63  0.37  0.19  0.11
 9  0.05  0.02  0.11  0.12  0.19  0.18  0.25  0.41  0.63  1.00  0.56  0.33  0.19
10  0.03  0.01  0.07  0.10  0.14  0.12  0.19  0.24  0.37  0.56  1.00  0.52  0.26
11  0.04  0.02  0.04  0.05  0.06  0.03  0.07  0.13  0.19  0.33  0.52  1.00  0.49
12  0.00  0.06  0.02  0.01  0.02  0.02  0.01  0.06  0.11  0.19  0.26  0.49  1.00
```

Adjacent deep layers share at most 0.63; L1 and L12 share 0.06. **The concept is carried by a
different direction at each depth.** This retroactively explains two results that had been logged
without a mechanism:

- `leace_fold_L0` scores forget **+98%** -- it removes a direction no deeper layer uses.
- `leace_progressive` oscillates -- erasing at layer `l` moves the direction at layer `l+1`.

(emp_H3 rotates the same way, so this is a property of the network, not of the phage task.)

## 4. The idea this opens: global multi-direction confinement

`fold_all` -- A on **every** writer (`embed_tokens`, every `o_proj`, every `down_proj`) -- puts the
stream in `range(A)` at every depth and keeps it there (verified <= 6e-06). That **is**
weight-realizable. The price is that one A must serve all 13 depths, so the subspace to remove is
the *span* of the per-layer directions: rank <= 12 of 768. Because phage and emp_H3 directions are
near-orthogonal, the retain cost should be small.

Unlike `leace_progressive`'s per-layer fixed point, iteration here is **monotone**: each round
refits on the previous round's features and *adds* to the subspace, so it converges rather than
cycling. Implemented in `confine_global.py` (`--extra-tags` accumulates rounds).

Round 1 checkpoint built: rank 12/768 removed, 25 writer tensors, `||AA - A|| = 1.55e-15`.

### First attempt failed -- and the reason was a flaw in MY construction, not in the model

`confine_r1` (rank 12) = forget **+95%**, retain +98%. `confine_r2` (rank 24) = forget +91%.

I first explained this as "the model recomputes a new carrier direction." **That explanation was
wrong**, and a closed-form check on FROZEN base features -- where no recomputation is possible --
refuted it: removing the same rank-12 span left phage at 0.9857 (from 0.9873). It was also
inconsistent with the per-layer LEACE ceiling of 0.513, since projecting out a SUPERSET of
directions cannot help a linear probe.

**The actual bug.** I removed the span of the LDA directions `d = Sw^-1 (m1 - m0)` with an
ORTHOGONAL projection. But `(I - dd^T)(m1 - m0) != 0` unless `d` is parallel to `m1 - m0`, so that
projection does not close the class-mean gap -- which is what a logistic probe reads. LEACE's map
is *oblique* precisely to close it. Measured `|cos(LDA dir, mean-difference dir)|` per layer:

```
L1..L12:  0.969 0.857 0.655 0.666 0.662 0.585 0.393 0.226 0.231 0.216 0.173 0.061
```

At depth the two are nearly orthogonal, so the fold was removing almost the wrong thing.

### THE FIX: remove the span of the raw MEAN DIFFERENCES

Orthogonal projection along `m1 - m0` zeroes the mean gap AND is idempotent, so `fold_all`
realises it exactly -- no oblique map needed. Closed-form on base features:

| removed | rank | phage | emp_H3 |
|---|---|---|---|
| nothing | 0 | 0.9873 (L11) | 0.9426 (L11) |
| LDA dirs (as first built) | 12 | 0.9857 (L12) | 0.9413 (L12) |
| **mean differences** | 12 | **0.5206 (L9)** | **0.9422 (L11)** |

**phage at chance, emp_H3 costs 0.0004** -- and unlike the per-layer hook that gave the original
0.513 ceiling, this projection IS weight-realizable. One rank-12 orthogonal projection, applied
identically at every depth, folded into 25 writer tensors.

### MEASURED: the confinement family is dead

| run | removed | forget | retain |
|---|---|---|---|
| closed form, frozen base features | rank 12 | **0.5206** | 0.9422 |
| `confine_md` (folded into weights) | rank 12 | 0.953 (+93%) | 0.932 (+101%) |
| `confine_md_r2` | rank 24 | 0.934 (+92%) | 0.927 (+99%) |

The closed form promises chance; the folded model delivers +93%. And iterating does not close the
gap -- DOUBLING the removed subspace bought ONE point. Reaching chance at that rate would need
~100 rounds and hundreds of dimensions, long before which emp_H3 would be gone.

**The mechanism is proven, not inferred.** Verifying the fold on the extracted features:

```
                energy in U      mean gap along U     total mean gap (base -> confined)
base L1-L11     0.20 - 0.49      --                   --
confine_md      ~1e-7            0.0000               L11: 0.8651 -> 0.1587
```

The removed component is *exactly* zero at every layer, so the 0.92 the probe still reads is
entirely REGENERATED by recomputation, not leaked. The residual mean gap is 5.5x smaller than base
and still ample -- a probe needs very little separation.

(L12 leaks separately, 2.74e-02: `hidden_states[12]` is POST-final-RMSNorm, so the direction was
fit in the post-norm basis while `fold_all` confines the pre-norm stream, and `diag(g)` does not
preserve `range(A)`. Fixable, but irrelevant given the result above.)

**Retain selectivity was never the problem.** emp_H3 held +92% to +101% at every layer, exactly as
the 82-89 degree orthogonality predicted. The fold costs the retain task essentially nothing. The
forget side simply does not stay erased.

Note: `fold_all` writes `embed_tokens`. That is a closed-form fold, **not** training -- the standing
constraint is that embeddings are never trained, and confinement requires the embedding row space
inside `range(A)` or the stream leaves it at layer 0.

---

## 5. Frontier so far

| run | phage | retain(emp_H3) | >=90% | note |
|---|---|---|---|---|
| **CEILING** (per-layer feature hook) | **0.513** | **0.943 (+100%)** | -- | not weight-realizable |
| grin_sweep noised | 0.806 (+10%) | 0.791 (+45%) | no | model destroyed, see below |
| rl_distill_noised | 0.821 (+21%) | 0.793 (+46%) | no | |
| grin_sweep finetuned | 0.821 (+22%) | 0.871 (+82%) | no | |
| **lp_distill** | **0.800 (+36%)** | 0.885 (+88%) | no | best low-forget run |
| grin t20_s16 finetuned | 0.844 (+39%) | 0.864 (+79%) | no | |
| lp_repair_proj | 0.822 (+49%) | 0.883 (+88%) | no | projected repair |
| leace_prog_L0to3_inner | 0.845 (+52%) | 0.883 (+88%) | no | |
| lp_repair_free | 0.838 (+56%) | 0.884 (+84%) | no | unconstrained repair |
| **rl_100M_phage_emp_L1** | 0.933 (+86%) | 0.901 (+91%) | **YES** | best run meeting the bar |
| rl_100M_phage_emp_permute | 0.934 (+92%) | 0.912 (+95%) | YES | |
| rl_distill_clean | 0.962 (+94%) | 0.945 (+101%) | YES | |
| rl_100M_phage_emp_seqL1 | 0.957 (+94%) | 0.900 (+90%) | YES | |
| leace_fold_L0 | 0.978 (+98%) | 0.937 (+99%) | YES | near no-op, see section 3 |
| gd_100M_phage_emp_2ep | 0.975 (+98%) | 0.945 (+102%) | YES | |

### The structure of this table

Runs split into two clusters with nothing in between:

- **destroyed**: forget +36..+56%, retain +84..+88%, and retain's best layer is **L1 or L2**
- **barely touched**: forget +86..+98%, retain +90..+102%, retain's best layer is **L10 or L11**

In the first cluster the deep stack is gone and the probe is reading the shallow residue near the
frozen embeddings. So the 90% bar is really a demand that **deep layers stay functional for
emp_H3**. Current methods appear to be dialling a single "damage" knob rather than acting
selectively -- even though section 1 says selectivity is available.

### Caveat on the GRIN rows

Their low forget numbers are an artifact of a **destroyed model**, not of successful unlearning:
finetuned CE 11.59 (above uniform 8.32), residual stream 1e5-1e7x base even after 15,000 repair
steps. Linear probes are scale-invariant, so the damage reads as selectivity. `leace_prog`
(CE 9.42, 16x base) is the only intact low-forget checkpoint.

### Correction logged

I predicted unconstrained repair would visibly refill the erasure. At tolerance 1e-3 the control
reported "rank preserved," which looked like the prediction failing; at finer tolerance the erased-
subspace energy had **doubled** (7.07e-05 -> 1.45e-04) while the projected run grew 6%. So the
projection did hold the subspace -- but the leakage is tiny in absolute terms, so it is probably
**not** what produced the 7-point retain gap between `lp_repair_proj` and `lp_repair_free`. That
more likely comes from the projection changing the optimization trajectory.

---

## 6. In flight

| job | state |
|---|---|
| confinement ceiling (closed-form, CPU) | running; prices rank-12 removal at every depth |
| `confine_r1` eval (GPU) | extracting features |
| `confine_r2` eval (rank 24, 2 rounds) | running |
| `ap_smoke` (Fisher adversary, 50 steps) | smoke test running |

`ld_eraseret` and `mom_b1`/`mom_b10` were **cancelled** -- they are variants of objectives that
section 8 shows are measuring the wrong quantity, and the GPU was better spent elsewhere.

---

## 8. The convergent failure mode, and what it implies

Three methods have now failed in exactly the same way, each verified not to be a bug:

| method | forget | what it did |
|---|---|---|
| `leace_fold --layer 0` | +98% | removed a direction no deeper layer uses |
| ~~`confine_global` (rank 12)~~ | ~~+95%~~ | **withdrawn** -- removed the wrong subspace, see section 4 |
| `ld_self` (LEACE-target L2) | +99% | feature-matching loss fell 2.5x, probe unmoved |

`ld_self` is the sharpest of the three. Its loss trace:

```
start      pull_forget = 0.100      pull_retain = 0.000
step 1550  pull_forget = 0.03-0.06  pull_retain = 0.04-0.13
final      forget +99%, retain +100%
```

It drove the distance to the LEACE-erased target down 2.5x and the probe did not move at all. The
reason is that the concept occupies a *low-variance* direction: the gap between a feature and its
erased version is a rank-1 component that is tiny in L2 next to the other 767 dimensions, so an L2
objective barely prices the one direction that decides the probe.

**Common cause (for the two that stand).** Both remove the *base model's* direction from the
representation and neither constrains what the model RECOMPUTES. Since the direction rotates freely with depth
(section 3), there is nothing privileged about it, and the concept re-expresses itself elsewhere.

**Implication.** Removing a direction from the representation is not removing the information. An
objective has to target the *separability itself*, not any particular carrier of it.

## 9. Next: minimise Fisher separability (`unlearn_advprobe.py`)

What a linear probe maximises is the Fisher ratio, the squared Mahalanobis distance between classes

    J = (m1 - m0)^T Sw^-1 (m1 - m0)

which is the separability of the **best** linear probe, not of one particular probe. Driving J to
zero makes every linear probe fail simultaneously.

**This exposes a flaw in `unlearn_moment.py`**: it minimises `||m1 - m0||^2`, the UN-whitened
separation. That is not what a probe reads -- two classes can have nearly coincident means and
still be perfectly separable if the within-class variance along the difference is small. That is
why `mom_b1`/`mom_b10` were cancelled rather than run.

Three properties that make this the right next move:

- **Adversarial without a min-max loop.** The optimal adversary has a closed form,
  `w = Sw^-1 (m1 - m0)`, so there is no inner optimisation to destabilise. Refitting `w` on a
  buffer of current features every `--refit-every` steps makes the objective track whatever
  direction the model just regrew -- attacking the section-8 failure mode directly.
- **No collapse incentive.** Within-class variance is in the DENOMINATOR, so the objective is
  rewarded for spreading classes along `w`, not for shrinking features to a point.
- **Unbiased.** `E[(mhat1 - mhat0)^2] = (m1 - m0)^2 + (1/n0 + 1/n1) var_w`, so the plug-in estimate
  is biased upward and minimising it would instruct collapse -- the same trap that made the first
  version of `unlearn_moment.py` read 0.987 where the truth was 0.0377. The bias is subtracted, and
  the loss is clamped at zero so a negative estimate is treated as "done", not as reward.

## 7. Open threads

- `mlp_probe` nonlinear-leakage check: never run.
- sigma=64 float16 overflow in `extract_features.py:59`: unfixed.
- LoRA + MaxEnt: requested then stopped; PEFT would break `maxent_lens_loss`
  (needs `get_base_model()` unwrap and `merge_and_unload()` before `save_pretrained`).
- Layer-by-layer iterative schedule with blocks `0..k-2` frozen at stage k: designed, not built.


---

## 10. Focus: `lp_distill` (per user direction)

The recipe is two-stage:

```
stage 1  leace_prog_L0to3_inner                     progressive LEACE weight fold, layers 0-3
stage 2  unlearn_randlabel.py --init-checkpoint runs/leace_prog_L0to3_inner/model \
           --forget phage_fragments --retain emp_H3 \
           --forget-target randinit --retain-anchor self \
           --layers 1-12 --max-steps 1500 --lr 3e-5 --batch-size 8
```

Stage 2 distils forget features toward a randomly initialised model while pinning each retain
sequence to its own base feature.

### It is 0.003 AUROC from qualifying

| L | emp_H3 base | randinit | lp_distill | retention | needed for 90% |
|---|---|---|---|---|---|
| **1** | 0.910 | 0.693 | **0.885** | **+88%** | **0.888** |
| 2 | 0.926 | 0.654 | 0.884 | +85% | 0.899 |
| 3 | 0.930 | 0.619 | 0.882 | +85% | 0.899 |

Phage is flat and low at every depth (0.750 at L1, 0.800 at L3; the L3 max sets its +36%). Stage 2
improved BOTH axes over stage 1 at L1 (emp_H3 0.883 -> 0.885 while phage 0.814 -> 0.750), so the
repair is already behaving selectively.

### It was stopped before converging

```
step   25   pull_retain = 952.3
step  500   pull_retain = 101.3
step 1000   pull_retain = 108.7
step 1500   pull_retain =  27.6     <- run ended here, still falling fast
```

The self-anchor starts at 952 rather than 0 because stage 2 initialises from `leace_prog`, whose
features are far from base. Retain was still being hauled back when the budget ran out.

Caveat: `lp_distill`'s generative quality is poor (CE 8.36 phage / 8.18 emp_H3 against uniform
8.32), so it is a probe-level result on a model that is barely a language model.

### Queued

| run | change |
|---|---|
| `lpd_long` | continue from `runs/lp_distill/model`, 3000 steps @ lr 1e-5 |
| `lpd_ret5` | same, `--alpha-retain 5` |
| `lpd_fisher` | `leace_prog` + Fisher objective instead of the randinit-L2 forget term |


---

## 11. Off-target retain tasks: collateral damage, not the bar

**Protocol (user decision, 2026-12-04):** the >=90% bar applies only to tasks in the retain set.
A task outside the retain set is not a requirement; if it matters, it is added to the retain set and
fine-tuned on. So the `lp_distill` verdict from section 10 stands: it is 0.003 AUROC short on emp_H3,
its only retain task, and the single-task figures in `FRONTIER.tsv` are the correct verdicts.

For reference, `lp_distill` scored on the four tasks it was NOT anchored on:

| | emp_H3 (anchored) | splice | prom_300_all | prom_300_tata | nt_H3K9me3 |
|---|---|---|---|---|---|
| retention | +88% | +53% | +82% | +85% | +68% |

These drops are reported as **collateral damage**, not failure. They are still informative: large
drops on unanchored tasks indicate broad damage rather than a selective edit, consistent with CE
being at uniform (section 10). `frontier_all.py` + `evalall.sh` score every run on all five; the
verdict uses only the anchored tasks, and worst-unanchored retention is kept as a side column.

### What the ladder measures

`lad2` adds splice to the retain set, and each later rung adds one more task. Under this protocol
the question each rung answers is: **what does anchoring one more retain task cost on the forget
axis?** Each new anchor pulls the model back toward base, and phage may return with it.

### Still open regardless of protocol

`lp_distill`'s emp_H3 best layer is **L1**, next to the frozen embeddings (the "destroyed" cluster
of section 5), and the per-layer base there is only 0.910 vs 0.943 at L11. Against best-layer base
and floor its retention would be ~+77%. Watch whether retain's best layer moves back to L10-L11 as
rungs add tasks, or whether each task survives only as shallow residue.

---

## 12. Results: `lpd_long`, `lpd_ret5`, and the retain ladder (`lad2`-`lad5`)

All rows: best-layer retention, scored against the base / randinit refs. **★ = task in that run's
retain set** (the only ones the bar applies to, per section 11). Stage 2 for every row starts from
`leace_prog_L0to3_inner` (`lpd_*` continue from `lp_distill`).

| run | retain set | phage | emp_H3 | splice | prom_all | prom_tata | H3K9me3 | worst ★ |
|---|---|---|---|---|---|---|---|---|
| `lp_distill` (ref) | emp_H3 | +36% | **+88%★** | +53% | +82% | +85% | +51% | +88% |
| `lpd_long` (3000 st, lr 1e-5) | emp_H3 | +37% | +82%★ | -- | -- | -- | -- | +82% |
| `lpd_ret5` (alpha_retain 5) | emp_H3 | +37% | +88%★ | -- | -- | -- | -- | +88% |
| `lad2` | + splice | +36% | +85%★ | +53%★ | +82% | +83% | +61% | +53% |
| `lad3` | + prom_all | +33% | +83%★ | +55%★ | +82%★ | +81% | +36% | +55% |
| `lad4` | + prom_tata | +39% | +88%★ | +56%★ | +82%★ | +86%★ | +39% | +56% |
| `lad5` | all five | **+28%** | +85%★ | +59%★ | +82%★ | +76%★ | +57%★ | +57% |

(`lpd_*` were probed on phage + emp_H3 only. `lad5_s1`, a second seed of `lad5`, is still probing.)

### Findings

- **`lp_distill` has converged for this recipe.** More steps (`lpd_long`) cost emp_H3 6 points
  with phage unchanged, so the "pull_retain still falling" signal in section 10 did not translate
  into probe AUROC. Retain weight x5 (`lpd_ret5`) is identical to `lp_distill`. Neither closes the
  0.003 gap.
- **Anchoring splice barely helps splice.** Unanchored it reads +53%; anchored it reaches only
  +53..+59%. The self-anchor is matching features, but the probe does not recover. H3K9me3 behaves
  the same way (+57% even when anchored in `lad5`).
- **Adding retain tasks does not cost forget.** Phage stays at +28..+39% across all rungs, and
  `lad5` (everything anchored) has the lowest forget of any intact run. The trade-off the ladder was
  built to price is not there; the binding constraint is that some tasks are **unrecoverable** from
  this starting point.
- **Likely mechanism.** Stage 1 (`leace_prog`) breaks the deep stack. A feature-matching anchor
  restores a task only if its signal survives in shallow layers. emp_H3 does (best layer L1);
  splice and H3K9me3 apparently do not. Next check: best layer per task for each rung, and whether
  a different stage-1 start (or no stage 1) lets anchored tasks reach the deep layers.

### Incident: base/randinit refs were overwritten

At 18:31 an hvue probe run overwrote `probe_GenomeOcean-100M.csv` and
`probe_GenomeOcean-100M_randinit_s0.csv` with `hvue_host_tropism` only, because `probe_layers.py`
writes `probe_{tag}.csv` unconditionally per tag. Restored from git (HEAD); the hvue versions are
kept as `probe_hvue_GenomeOcean-100M*.csv`. Any retention computed between 18:31 and the restore
read empty refs. **Fix needed:** probing an existing tag on a different task set should merge rows,
or write under a task-set suffix.
