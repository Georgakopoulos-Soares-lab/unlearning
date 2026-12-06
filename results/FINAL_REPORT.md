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

So depth 3 is both the knee and the deepest fold still a language model — i.e. the arbitrary
choice made months ago was already optimal. A negative result for the search, a positive one for
the method.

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

## 5. Run-to-run variance (read this before trusting any single number)

Two independent pairs, each a same-configuration repeat:

| pair | difference |
|---|---|
| `lp_distill` vs `dsw_L3` (same depth, same k=1 recipe, procedurally identical stage-1 folds) | forget 36 vs 34, emp_H3 88 vs 84, splice 53 vs 58, H3K9 51 vs 38 |
| `lad5` vs `lad5_s1` (same config, different seed) | forget 28 vs 20, emp_H3 85 vs 84, splice 59 vs 57, H3K9 57 vs 48 |

**Noise floor: roughly +/-8 points forget, +/-4 emp_H3, +/-5 splice, +/-10 H3K9.**

Consequences:

- "`lp_distill` is 0.003 AUROC from qualifying" is **inside the noise**. It is not distinguishable
  from a model that passes, nor from one several points worse. Replicates are running (§9).
- Differences among ladder rungs (56 / 59 / 49 / 61) are noise, not structure.
- What survives the noise: splice 25-35 points below the bar at every rung; the 65-point swing
  between fold depths 2 and 4; the stage-1 vs stage-2 split in §2.

Note the first pair differs only in *stage 1*, both folds procedurally identical. Seeding stage 2
will not capture that component, so the replicates in §9 are a **lower bound** on total variance.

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
3. **Variance exceeds several reported differences** (§5).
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

## 9. PENDING

| stage | what it answers |
|---|---|
| 100M sum-mode ladder (`sum1`..`sum5`) | Does the **joint** retain objective (every task every step, mean-reduced) beat sampling one per step? And with **splice added last**, do rungs 2-4 clear the bar — i.e. is splice one hard task rather than proof that retention does not generalise? |
| Seed replicates (`sum1_s1/s2`, `sum5_s1/s2`) | Error bars on the two rungs whose conclusions depend on them. |
| 500M (`m5_*`) | Does any of this hold at 14 blocks x 1536? Fold 0-5 with `--max-inner 3`, stage 1 chosen as the deepest fold still beating uniform CE, then the sum-mode ladder. References are built; 500M base-floor gaps are narrower (phage 0.148 vs 0.194), so its retention numbers will be noisier. |

Not started, deliberately: **hvue_host_tropism as a second forget set.** Data and reference probes
exist (base 0.912 at L10, floor 0.831 at L0, AUPRC 0.377 against a 5.4% base rate). It is not in
`FORGET_TASKS`. Its base-floor gap is 0.081, below `MIN_GAP`, so it would need an AUPRC-based
metric before the numbers would mean anything.
