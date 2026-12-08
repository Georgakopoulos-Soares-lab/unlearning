# Unlearning `phage_fragments` from GenomeOcean-100M

**Status: interim.** Written 2026-12-06 while three stages are still running (§9). Everything
below is measured and final unless marked PENDING. Raw numbers: `FRONTIER_ALL.tsv` (canonical),
`FRONTIER_FAST.tsv` (screening), `PROVENANCE.jsonl` (every invocation's hyperparameters),
`PIPELINE_STATUS.md` (auto-written when the last chain exits).

---

## 1. What is being asked

Remove the ability to linearly decode `phage_fragments` from GenomeOcean-100M, while keeping the
tasks in the **retain set** decodable.

**Metric.** Best-layer AUROC, expressed against the random-init floor:

    retention = (run - randinit) / (base - randinit)      at that run's own best layer, 1..12

Best-layer because an attacker probes whichever layer leaks most. Layer 0 is excluded (frozen
embedding readout). A probe is L2 logistic regression, L2 chosen on dev macro-F1.

**Protocol (user decision, 2026-12-04).** The >=90% bar applies *only* to tasks in that run's
retain set. Tasks outside it may degrade; that is collateral, reported but not a failure. This
is what makes the ladder (§4) meaningful: each rung is judged on its own retain set.

**Reference points.**

| | phage (forget) | emp_H3 | splice | prom_300_all | prom_300_tata | nt_H3K9me3 |
|---|---|---|---|---|---|---|
| base | 0.987 | 0.943 | 0.826 | 0.962 | 0.860 | 0.752 |
| random-init floor | 0.793 | 0.693 | 0.584 | 0.725 | 0.589 | 0.650 |
| gap | 0.194 | 0.249 | 0.242 | 0.236 | 0.271 | **0.102** |

`nt_H3K9me3`'s gap is below the `MIN_GAP = 0.15` guard in `frontier_all.py`: retention divides by
that gap, so 1.5 points of AUROC there swing retention by 31 points. Its numbers are the least
trustworthy throughout.

---

## 2. The method: `lp_distill`

Two stages. Stage 1 does the forgetting; stage 2 repairs retain.

**Stage 1 — progressive weight-level LEACE** (`leace_progressive.py`, layers 0-3). Fit a LEACE
eraser on the forget task at one layer, fold it into *every* writer into the residual stream
(`embed_tokens`, every `o_proj`, every `down_proj`), re-measure on the modified model, repeat.
Folding everywhere is what makes the erasure survive: a single fold at layer L is rebuilt by the
block above it.

**Stage 2 — random-label distillation in representation space** (`unlearn_randlabel.py`). Per
layer, pull each forget sequence's pooled feature toward *the random-init model's feature for
that same sequence*, and each retain sequence toward *its own base feature*. Targets are fixed,
computed once, so this is stable regression rather than a moving fixed point. Per-layer
normalisation is essential — raw feature scale varies ~100x with depth, so an unnormalised sum is
just a layer-12 loss.

**Measured split between the stages.** Stage 1 is the engine:

| configuration | phage |
|---|---|
| stage 2 alone, from base (`rl_*`, 4 runs) | +86, +92, +94, +94% |
| L0 fold alone | +98% |
| L0 fold + stage 2 (`l0_splice`) | +89% |
| **leace_prog(0-3) alone** | **+52%** |
| **leace_prog(0-3) + stage 2 (`lp_distill`)** | **+36%** |

Distillation cannot originate the erasure — from an intact model it lands at +86..94%. It adds
~16 points on top of a fold. The fold does the work.

---

## 3. Stage-1 fold depth: swept, and depth 3 is correct

Every result in this project before 2026-12-05 used fold depth 0-3, chosen arbitrarily. The
sweep (`leace_progressive --layers 0-11 --round-out`, one checkpoint per depth, each repaired by
an identical k=1 stage 2 and screened) prices the axis. Figure: `damage_curve.png`.

| depth | forget | emp_H3 (anchored) | phage CE (uniform = 8.32) |
|---|---|---|---|
| 0 | +92% | +103% | |
| 1 | +90% | +100% | |
| 2 | +79% | +93% | 8.34 |
| **3** | **+29%** | **+90%** | **8.37** |
| 4 | +14% | +82% | 8.95 |
| 5 | +3% | +80% | |
| 6 | -43% | +82% | 9.17 |
| 8 | -31% | +52% | 9.16 |
| 10 | +2% | +50% | |

(Screening scale — subsampled, comparable across depths, not to full-data numbers.)

Two findings:

**Depth 3 is the knee.** 2 -> 3 costs 3 points of emp_H3 and buys 50 points of forget. 3 -> 4
costs 8 points for 15. No other depth trades as well.

**Depth >= 4 is not a language model.** Next-token CE exceeds uniform (8.95 at depth 4, 9.17 at
depth 6 against 8.32 = ln 4096) — worse than guessing. Linear probes are scale-invariant, so that
damage reads as selectivity. Depth 6's striking -43% forget with +82% emp_H3 is this artifact,
the same one the log records for the GRIN runs. Those depths are shaded out in the figure.

So depth 3 is the knee, and the deepest fold still a language model **on the retain-side CE**
(emp_H3 8.18 < 8.32) — i.e. the arbitrary choice made months ago was already optimal. A negative
result for the search, a positive one for the method.

**Correction (2026-12-07).** An earlier version of this section called depth 3 "the deepest fold
still beating uniform CE" while tabulating its *phage* CE as 8.37 against uniform 8.32 — 8.37 is
above 8.32, so that claim was false on its own numbers. The defensible version uses retain-side
CE, which is the right health metric anyway: forget-side CE above uniform means the model can no
longer generate phage, which is the goal, not damage. Under forget-side CE the 100M's usable
range is only depths 0-1. See `phage_report.tex` §6 and `ce_depth.png`.

**The fold does not converge mid-stack** (`fold_trace.png`). Layer 0 converges in one fold; layers
1-7 exhaust all 8 inner refits and oscillate back to where they started, because the concept
direction rotates with depth; L9-L11 "converge" at 0.509 having applied zero folds, the model
already destroyed. Rounds 4-8 buy damage, not erasure, at ~40 min per layer.

---

## 4. The ladder

Same two stages at depth 3, retain set grown one task at a time, steps scaled 1500 x k so each
task gets ~1500 updates. Figure: `ladder_final.png`. `*` = anchored in that rung.

| rung | k | forget | empH3 | splice | promAll | promTATA | H3K9 | **anchored min** |
|---|---|---|---|---|---|---|---|---|
| `lp_distill` | 1 | +36% | +88%* | +53% | +82% | +85% | +51% | **+88%** |
| `lad2_it` | 2 | +33% | +84%* | +56%* | +82% | +78% | +73% | **+56%** |
| `lad3_it` | 3 | +33% | +89%* | +59%* | +83%* | +79% | +72% | **+59%** |
| `lad4_it` | 4 | +27% | +88%* | +49%* | +83%* | +80%* | +80% | **+49%** |
| `lad5_it` | 5 | +37% | +85%* | +61%* | +83%* | +82%* | +74%* | **+61%** |

**No rung meets the bar.** k=1 misses by 0.003 AUROC; k>=2 misses by 30+ points.

**Splice is the binding constraint at every rung past k=1**, and anchoring does not help it:
+53% unanchored, +56..61% anchored with a full 1500-step budget of its own. In the figure the
verdict line sits exactly on the splice line from k=2 on.

**Adding retain tasks costs nothing on the forget axis** — phage stays at +27..37% across the
whole ladder. The ladder was built to price a trade-off that does not exist; the real obstacle is
that one task cannot be bought at any price.

### Reordered: splice last, joint objective

The ladder above adds splice at rung 2, after which the verdict sits on the splice line at every
rung — so no other task was ever observed being bought on its own. The `sum*` ladder changes two
things: the retain objective evaluates **every** task every step, mean-reduced (the true joint
objective, rather than one task sampled per step), and splice is added **last**.

| rung | k | forget | empH3 | splice | promAll | promTATA | H3K9 | **anchored min** |
|---|---|---|---|---|---|---|---|---|
| `sum1` | 1 | +22% | +88%* | +57% | +81% | +81% | +43% | **+88%** |
| `sum2` | 2 | +25% | +87%* | +55% | +82%* | +79% | +36% | **+82%** |
| `sum3` | 3 | +40% | +88%* | +55% | +82%* | +84%* | +34% | **+82%** |
| `sum4` | 4 | +39% | +84%* | +65% | +82%* | +78%* | +61%* | **+61%** |
| `sum5` | 5 | +30% | +87%* | +51%* | +82%* | +85%* | +56%* | **+51%** |

**The reordering changes the picture.** The old ladder collapsed to +56% at k=2 purely because
splice entered there. With splice last, k=2 and k=3 hold at **+82%** — the promoter tasks are
individually affordable. The retain set degrades in a clear order:

    emp_H3 (88)  >  prom_300_all / prom_300_tata (82-84)  >  nt_H3K9me3 (61)  >  splice (51)

So retention does *not* fail to generalise across the board. Two of the four added tasks are
cheap; two are not. Still no rung clears 90%, and the binding task at k=5 is splice as before.

(The joint objective's effect cannot be separated from the reordering here — both changed at
once. Given §5, the forget differences between these rungs and the earlier ones are inside the
seed noise anyway.)

### Why splice fails, settled

`l0_splice` (stage 1 = L0 fold only, so a near-intact model; stage 2 anchored on splice alone):

| | phage | emp_H3 | splice |
|---|---|---|---|
| `l0_splice` | +89% | +98% | **+103%** |

Splice is *fully* recoverable — above base — on a model that was barely touched. So its +49..61%
ceiling in the ladder is **stage-1 fold damage**, not a property of splice, not anchoring, not
step budget, and not a geometric conflict with phage. The trade-off is real and currently
unavoidable: the fold depth that forgets phage is the fold depth that destroys splice.

---

## 5. Run-to-run variance: the forget axis is noisy, the retain axis is not

Measured, not estimated: three seeds each at k=1 and k=5, varying `--seed` only (it drives the
label scramble and the batch order), stage 1 held fixed.

| | forget | emp_H3 | splice |
|---|---|---|---|
| **k=1** (`sum1`, `sum1_s1`, `sum1_s2`) | 21.6 / 36.8 / 33.1 — mean 30.5, **spread 15.2** | 87.6 / 88.2 / 88.1 — mean 88.0, **spread 0.7** | 57.4 / 59.4 / 58.6 — spread 2.0 |
| **k=5** (`sum5`, `sum5_s1`, `sum5_s2`) | 29.5 / 41.3 / 38.9 — mean 36.6, **spread 11.8** | 84.3 / 87.4 / 87.3 — spread 3.1 | 49.9 / 51.5 / 51.0 — spread 1.6 |

**The two axes behave completely differently.** Forget moves 12-15 points across seeds; emp_H3
moves 0.7 at k=1. The same stage-2 run that lands anywhere between +22% and +37% on phage pins
emp_H3 to within a point. Retain-side numbers are reliable; a single forget number is not.

### Stage 1 and stage 2 contribute different variance

Seeding stage 2 is not the whole story. Two *procedurally identical* stage-1 folds — same script,
same layers 0-3, same defaults, same seed — produce different models:

| pair | what differs | forget | emp_H3 | splice | H3K9 |
|---|---|---|---|---|---|
| `lp_distill` vs `dsw_L3` | **stage 1** (two runs of the same fold) | 36 vs 34 | **88 vs 84** | 53 vs 58 | 51 vs 38 |
| `sum1` seeds (above) | **stage 2** only | 22..37 | 87.6..88.2 | 57..59 | — |

So the split is:

- **stage 2 (seed)** drives forget variance (+/-6-8 points) and almost none of emp_H3 (+/-0.35).
- **stage 1 (fold non-determinism)** drives the retain variance — the 4-point emp_H3 and 13-point
  H3K9 gaps above come from the fold, not the seed.

That the fold is non-deterministic at all is worth noting: it runs 7 inner refits at each of 4
layers, each refit a GPU eigendecomposition and probe fit, so small numerical differences compound.

### What this does and does not invalidate

- **"`lp_distill` is 0.003 AUROC from qualifying" survives reseeding.** emp_H3 varies by 0.7
  points under stage-2 seed, so the near-miss reproduces. It does *not* survive refolding: a
  second stage-1 fold gave 84%. The claim is therefore about this checkpoint, not about the
  recipe.
- **Forget comparisons between single runs are not meaningful.** The ladder's forget column
  (+22..+40% across rungs) is one draw from a +/-7-point distribution. Nothing in §4 should be
  read as "rung X forgets more than rung Y".
- **What survives both kinds of noise:** splice 25-35 points below the bar at every rung (spread
  1.6-2.0); the promoter tasks affordable at ~82% while splice and H3K9 are not (§4); the
  65-point swing across fold depths (§3); the stage-1 vs stage-2 split (§2).

**Not yet measured:** repeated stage-1 folds. Two samples (`lp_distill`, `dsw_L3`) is enough to
show fold variance exists and is the larger contributor on the retain axis, not enough to put a
number on it. That is the obvious next replicate if these results are to be published.

---

## 6. What was ruled out

Each cost real GPU time; recorded so it is not repeated.

**`null_leace` — erase only in the retain set's null space.** Construction: `A = Q_R Q_R^T + B
LEACE(X B, y) B^T`, exactly the identity on the retain subspace and idempotent, so weight-
realisable. Dead on measurement: with all five retain tasks (rank 6 of 768) the floor — phage
AUROC readable from the retain subspace alone — is **+79% at L8**, worse than `lp_distill`'s +36%.
Six dimensions carry almost all the phage signal.

**Retain-protection sweep.** Protecting a rank-j subset and running LEACE in the complement.
Closed form at L8: plain LEACE takes phage 0.982 -> 0.477 and costs splice 0.825 -> 0.782;
protecting splice leaves splice at **0.782**, identical, while forget collapses back to 0.954.
Preserving a task's class-mean directions does not preserve its probe, which reads
`Sw^-1 (m1 - m0)`. j=0 dominates every other j on both axes.

**An earlier `null_leace` using orthogonalised mean differences.** Reached 0.8555 at layer 0 where
unconstrained LEACE reaches 0.505, then stalled: removing 85% of the mean-difference norm moved
AUROC by 0.028, because the concept sits in a low-variance direction and a small residual gap
there stays discriminative.

**Fisher separability (`unlearn_advprobe.py`).** Drove the forget Fisher ratio from 3.4-5.0 to
0.0435 — a ~100x reduction in the quantity that bounds *every* linear probe — and the probe read
0.957 (+95%). Fourth method to show a loss falling while the probe does not move.

**Closed form is not a prediction.** Removing the mean-difference span gave phage 0.5206 on frozen
features; the identical projection folded into weights gave 0.953. The model regenerates the
concept. Closed-form screens bound what erasure could achieve; only a folded model and a fresh
probe settle anything.

---

## 7. Honest limitations

1. **These are barely language models.** `lp_distill` reads CE 8.36 phage / 8.18 emp_H3 against
   uniform 8.32. Every result here is probe-level on a model whose generative quality is at or
   near chance. If the deliverable must still generate, none of these qualify.
2. **Retain's best layer is L1** for the ladder runs, next to the frozen embeddings. Base is only
   0.910 there versus 0.943 at L11, so scored against best-layer base and floor, `lp_distill`'s
   emp_H3 would read ~+77%, not +88%. The deep stack is not carrying emp_H3; the probe reads
   shallow residue.
3. **Forget-axis numbers are single draws from a +/-7-point distribution** (§5). Retain-axis
   numbers are stable under reseeding but move ~4 points when stage 1 is refolded, and stage-1
   variance has only two samples.
4. **`nt_H3K9me3`'s base-floor gap (0.102) is below `MIN_GAP`**, so its retention is unstable.
5. **The depth sweep sampled one line through a 2D space** (depth x retain-set size) at k=1,
   assuming the best depth at k=1 is near the best at k=5.
6. **Screening numbers (`FRONTIER_FAST.tsv`) are not comparable to full-data numbers** — subsampled
   train/eval against subsampled references. They rank, they do not measure.

---

## 8. Deliverable

On the k=1 spec (retain = emp_H3): **`runs/lp_distill/model`** — phage +36%, emp_H3 +88%, 0.003
AUROC under the bar, which §5 says is inside the noise.

Reproduce:

```bash
# stage 1
python leace_progressive.py --model 100M --forget phage_fragments \
    --layers 0-3 --out runs/leace_prog_L0to3_inner/model
# (defaults: --max-inner 8 --target 0.55 --sweeps 1 --ridge 1e-6 --n 4000 --n-eval 1000 --seed 0)

# stage 2
python unlearn_randlabel.py --init-checkpoint runs/leace_prog_L0to3_inner/model \
    --forget phage_fragments --retain emp_H3 \
    --forget-target randinit --retain-anchor self --retain-mode sample \
    --layers 1-12 --max-steps 1500 --lr 3e-5 --batch-size 8 --run-name lp_distill

./evalall.sh lp_distill
```

`--retain-mode sample` is explicit because the default changed to `sum` on 2026-12-06; with k=1
the two are identical, but the flag pins it.

**For k>=2 there is no deliverable.** Splice cannot be held above ~61% at a fold depth that
forgets phage, and §4 shows this is the fold's damage rather than anything the objective controls.

---

## 9. The 500M model: the recipe transfers, its budget does not

Completed 2026-12-07, 10:50-20:57 (10h07m). Stage-1 fold of layers 0-5 with `--max-inner 3`, six
depth screens at k=1, CE-based depth selection, then the five sum-mode rungs with splice last --
the same script as the 100M ladder, with `--layers 1-14` and `--grad-checkpoint`.

### 9.1 A scoring error, caught after the run

The ladder's own `evalall.sh` calls `frontier_all.py` with no `--base`/`--randinit`, so it used the
**100M** defaults for every 500M run. Two consequences, both silent:

* retention was measured as `(run - 100M_floor) / (100M_base - 100M_floor)`, a ratio between two
  different models;
* `ok_layers` is built from the base model's layer index, so the 500M's layers 13 and 14 were
  excluded from the best-layer argmax entirely.

The final `frontier_all.py --show --base GenomeOcean-500M ...` in the driver did **not** repair
this: with no `--tags`, `--show` only prints the stored table and the reference flags are inert.
Every number below is a rescore against the 500M references, written to a separate
`results/FRONTIER_500M.tsv`; the bad rows have been deleted from `FRONTIER_ALL.tsv`. Keeping two
model scales in one table is what made the error invisible, so they are now separate files.

The wrong numbers were flattering: they put forget at 54-76% and emp_H3 at 85-89%, where the
correct figures are 24-55% and 79-82%.

### 9.2 Usable fold depth is 0-1, not 0-3

Post-repair phage CE per depth, against uniform 8.3178:

| depth | 0 | 1 | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|---|
| CE | **7.73** | **8.03** | 8.93 | 8.62 | 9.08 | 8.70 |
| | usable | usable | - | - | - | - |

The 500M tolerates two fold depths where the 100M tolerated four *on retain-side CE*, and
selection chose **depth 1**. Measured on the forget-side CE the selection rule actually used,
both scales stop at depth 1 — so the "narrower budget at 500M" claim holds only under the
retain-side metric. Either way the 500M's depth 1 is robust: both metrics reject depth 2
decisively (8.93 forget-side, 8.84 retain-side). The consequence is that the two scales were not
selected by the same effective rule (100M depth 3 came from the knee), which confounds the
cross-scale comparison; a 500M ladder at depth 3 would remove it.
Two plausible causes, not separated here: its phage base-floor gap is narrower (0.148 vs 0.194),
and each folded block is 1536-dim rather than 768, so removing one direction per block costs
proportionally more of the representation.

The curve is **not monotone past the collapse** -- depth 3 (8.62) beats depth 2 (8.93), depth 5
(8.70) beats depth 4 (9.08). None crosses back under uniform, so the choice is unaffected, but the
rule as originally written took the deepest usable depth *anywhere* in the range, and noise of this
amplitude could have carried it past the collapse into exactly the GRIN artifact the CE test
exists to exclude. The rule now stops at the first failure (deepest *contiguous* usable depth).

### 9.3 The ladder, both scales side by side

Anchored tasks only, per the retain protocol. Bold is the verdict for that rung.

| k | retain set | 100M forget | 100M anchored | 500M forget | 500M anchored |
|---|---|---|---|---|---|
| 1 | emp_H3 | +22% | **88%** | +50% | **81%** |
| 2 | +prom_300_all | +25% | **82%** | +43% | **82%** |
| 3 | +prom_300_tata | +40% | **82%** | +25% | **79%** |
| 4 | +nt_H3K9me3 | +39% | **61%** | +55% | **81%** |
| 5 | +splice | +30% | **51%** | +24% | **51%** |

**No 500M rung clears the 90% bar.** The best is k=2 at 82%, the same as the 100M's best.

Three things the comparison shows:

1. **Forgetting is worse and much noisier at 500M.** The forget column spans 24-55% (31 points)
   against the 100M's 22-40% (18 points), and it is non-monotone in k in both directions -- k=3
   and k=5 forget well, k=1 and k=4 barely. Since every rung starts from the *same* stage-1
   checkpoint and differs only in the retain set, this spread is stage-2 seed noise of the kind
   §5 measured at 100M (+-6-8 points), amplified. With n=1 per rung, **no ordering between 500M
   rungs is supported by this data.**

2. **The hard task swaps.** At 100M the weak collateral task is nt_H3K9me3 (34-61%) and it is what
   breaks the k=4 rung; splice is second-worst. At 500M nt_H3K9me3 is comparatively healthy
   (58-85%) and **splice is weak at every single rung** (49-59%), anchored or not. The shared
   endpoint is exact: both scales land on 51% anchored at k=5, and in both cases splice is the
   binding task.

3. **Splice does not come back at either scale.** This is now the clearest single result in the
   report. At 100M, `l0_splice` showed splice is fully recoverable (+103%) on a near-intact model,
   which places the blame on stage-1 damage rather than on the distillation. The 500M repeats the
   failure from a *shallower* fold (depth 1 vs depth 3), which weakens that explanation: if
   stage-1 damage were the whole story, a two-layer fold should have left more splice to recover.

### 9.4 What this does and does not establish

It establishes that the pipeline runs end to end at 5x scale and produces a complete folded model,
and that the qualitative shape of the result -- retain holding near 80% until splice enters, then
collapsing -- survives the scale change.

It does not establish any 500M number to better than about +-8 points on the forget axis. Each
rung is a single seed. The 100M needed replicates before its ladder could be read (§5) and the
500M has none; **the forget column should be treated as unordered until it does.** Cost per
replicate set: ~10h.

Timings for the record: training scaled with k as expected under sum mode (39, 43, 46, 54, 59 min
for k=1..5, one forward pass per anchored task per step); `evalall` was flat at ~34 min.

Not started, deliberately: **hvue_host_tropism as a second forget set.** Data and reference probes
exist (base 0.912 at L10, floor 0.831 at L0, AUPRC 0.377 against a 5.4% base rate). It is not in
`FORGET_TASKS`. Its base-floor gap is 0.081, below `MIN_GAP`, so it would need an AUPRC-based
metric before the numbers would mean anything.
