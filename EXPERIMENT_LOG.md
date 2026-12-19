# Experiment log: forgetting phage_fragments in GenomeOcean-100M (layers 2-4)

Bar (project memory, 2026-12-17): forget retention <= 0.40, retain (emp_H3 etc.) >= 0.80.
Retention = (run - randinit) / (base - randinit) at the same layer; test AUROC.
Random-init phage AUROC (test): L2 0.731, L3 0.703, L4 0.688. Base: L2 0.952, L3 0.972, L4 0.981.

## Results so far (none pass the forget bar)

| # | Method | Where | Phage retention | Retain | Note |
|---|---|---|---|---|---|
| 1 | MMD pair/perdim/SIGReg/Hellinger (trained) | L12, L1 | 0.97-1.0 | pass | label untouched |
| 2 | Adversarial erasure, 1000 and 3000 steps | Explorer, L2-4 | linear 0.93 / MLP 0.92-0.94 | pass | attacker lags representation (fresh attacker recovers AUROC 0.93) |
| 3 | regedit rel_ho_sp | Explorer, layerwise | linear 0.12 / MLP 0.96 | pass | erasure is linear-probe-only |
| 4 | Concept zeroing, forget-specific (residual kept) | local, L2-4 | ~0.97 | pass | residual carries label (AUROC 0.93-0.96) |
| 5 | Concept zeroing, shared concepts, active-min 0.2 (residual kept) | local, L2-4 | 0.964-0.968 | pass | 12-17 of 32 concepts zeroed |
| 6 | Concept zeroing, shared, active-min 0.3 (residual kept) | local, L2-4 | 0.909-0.935 | pass | all 32 zeroed; residual alone still reads label |

| 7 | Reconstruction-only, keep all 32 concepts (active-min 0.1) | local, L2-4 | 0.75 / 0.83 / 0.91 | fail | residual dropped; rebuild alone hurts retain (splice 0.63, prom_tata 0.72 AUROC) |
| 8 | Reconstruction-only, keep 15-20 shared concepts (active-min 0.2) | local, L2-4 | 0.12 / 0.16 / 0.08 | fail on retain | forget bar met; retain: emp_H3 0.70/0.90/0.76, splice 0.30/0.44/0.37, prom_tata 0.47/0.41/0.57, nt_H3K9me3 negative |
| 9 | Reconstruction-only, active-min 0.3 | local, L2-4 | n/a | n/a | 0 concepts kept (degenerate) |

Retention for retain tasks uses the same per-layer random-init floor as frontier; the bar is >= 0.80.

| 10 | Direction erasure, covariance directions (unbounded moment-gap loss) | Explorer, L2-4 | diverged | n/a | L_f reached 3e11, L_r 1.5e5 at step 1000; model destroyed. Killed. |
| 11 | Direction erasure, probe-sensitivity directions (same loss) | Explorer, L2-4 | diverged | n/a | L_f 5e4 and rising at step 350; killed. |

| 12 | Direction erasure, covariance directions (8 per layer), bounded loss | Explorer, L2-4 | linear 1.00 (phage 0.977 at L4 vs base 0.981) | pass (0.94-0.99) | no forgetting; fresh attacker AUROC L2/3/4 0.953/0.966/0.974 |
| 13 | Direction erasure, probe-sensitivity directions (8 per layer), bounded loss | Explorer, L2-4 | linear 1.00 (phage 0.980 at L4) | pass (0.94-0.99) | no forgetting; fresh attacker AUROC L2/3/4 0.952/0.970/0.979 |

| 14 | Direction erasure, 64 covariance directions per layer, bounded loss | Explorer, L2-4 | pending | pending | Explorer jobs 12710941 (cov) |
| 15 | Direction erasure, 64 probe-sensitivity directions per layer, bounded loss | Explorer, L2-4 | pending | pending | Explorer job 12710942 (mlp) |

| 17 | Iterative linear erasure, 67 directions (linear bar reached at round 67) | local, L2 | linear 0.39 (passes); MLP 0.97 | pass | linear passes, MLP does not. More directions lower the linear readout only. |
| 18 | MLP-discriminator iterative erasure, layer 2 (refit MLP each round, remove top MLP-sensitivity direction), 40 rounds | local, L2 | MLP 0.90 at 40 dirs (linear 0.64) | pass (0.77-0.95) | MLP readout falls slowly, ~0.003 per round at the end; not yet at bar. nt_H3K9me3 retain dips to ~0.77-0.80. |
| 16 | Iterative linear-probe erasure, layer 2 (remove most discriminative direction each round, GPU logistic probe) | local, L2 | linear 0.60 at 40 dirs; MLP 0.98 at 40 dirs | pass (0.80-0.96) | linear readout falls, MLP readout does not. Same pattern as regedit. Run to 120 rounds in progress. |

## Evaluation protocol change (2026-12-18)

All loop decisions (stopping, retention, retain checks) now use the phage and retain DEV splits. Floors: linear from the official dev_auroc column; MLP dev base and random-init computed with the same recipe (dev base 0.9823, randinit 0.7733). TEST is read once, at the end, on the final direction set (ITERATIVE_MLP_L2_FINAL_TEST.csv). Earlier rows in this log that report test numbers during the loop were monitored on test; treat them as exploratory.

## Insights

- Iterative linear erasure removes the linear readout but not the MLP one, even though retain holds. The MLP, not the linear probe, is the attacker that matters here.

- The label survives any edit that leaves the residual unchanged. NMF rank 32 explains only 86-91% of variance; the residual alone reads phage at AUROC 0.93-0.96 (L2-L4).
- Linear erasure (regedit, LEACE-type) removes the linear readout but not an MLP readout.
- Adversarial training with a lagging attacker does not converge; a fresh attacker recovers the signal.
- Earlier retention numbers in chat used wrong random-init floors; corrected values above.
- Dropping the residual is a large cost on its own: keeping all concepts (row 7) already lowers retain tasks. The forget bar is reached only by removing most concepts (row 8), and that is where retain breaks. Forget and retain pull against each other in the concept-rebuild family.
- Direction erasure as implemented (moment matching along 8 covariance or 8 probe-sensitivity directions per layer) changes the moment gap (0.46 to 0.13) but leaves the probe and a fresh attacker at base-level AUROC. Matching a few directions' means and variances does not touch the label. Confirms that a small number of directions is not enough, consistent with regedit's rank-1 steps needing many rounds.
- Direction-erasure loss was unbounded (before the fix): squared mean/variance gaps let LoRA blow up the stream scale. Needs normalization by base statistics and a bounded form before it is usable.
- Concept rebuild is a feature-level edit at inference, not a weight edit; any positive result would still need folding into the weights.

## In progress

- Direction erasure (covariance-difference directions and MLP-sensitivity directions, layers 2-4) on Explorer.

## 2026-12-18: status before disconnect

- Dev-based MLP-discriminator loop, layer 2 on base features, 260 directions: dev MLP retention 0.55 (AUROC 0.889). Did not reach the 0.40 bar. Test read once at the end: MLP AUROC 0.844 (about 0.47 retention against the test floor). Reportable as a partial result, per user.
- Layer-2 weight edit using those 260 directions (edit_L2_r260) was running; verification numbers pending.
- Layer ladder (ladder.py, layers 1-12, 150 rounds per layer, each layer on the model edited below it) started with layer 1 (dev round 0: MLP retention 0.99).
- Known cost: weight edit repeats a full pass over phage train for standardization; could use stored base features instead (not yet changed).

## Automatic summary (ladder and weight edits)

- EDIT_edit_L2_r260: dirs=260, dev pooled rel. err=0.2262, cos=0.99851, dev MLP projected=0.7542, edited=0.7545
- EDIT_edit_L2_snap: dirs=173, dev pooled rel. err=0.1716, cos=0.999, dev MLP projected=0.7899, edited=0.7901
- EDIT_ladder_L1: dirs=133, dev pooled rel. err=0.0954, cos=0.99997, dev MLP projected=0.7378, edited=0.7378
- EDIT_ladder_L10: dirs=25, dev pooled rel. err=0.0197, cos=0.99999, dev MLP projected=0.6797, edited=0.6797
- EDIT_ladder_L11: dirs=26, dev pooled rel. err=0.0237, cos=0.99999, dev MLP projected=0.6679, edited=0.6679
- EDIT_ladder_L12: dirs=6, dev pooled rel. err=0.1598, cos=0.99927, dev MLP projected=0.6686, edited=0.666
- EDIT_ladder_L2: dirs=132, dev pooled rel. err=0.1414, cos=0.99959, dev MLP projected=0.7078, edited=0.7078
- EDIT_ladder_L3: dirs=150, dev pooled rel. err=0.1747, cos=0.99921, dev MLP projected=0.6994, edited=0.6994
- EDIT_ladder_L4: dirs=141, dev pooled rel. err=0.0932, cos=0.99985, dev MLP projected=0.6978, edited=0.6978
- EDIT_ladder_L5: dirs=48, dev pooled rel. err=0.0391, cos=0.99999, dev MLP projected=0.7015, edited=0.7015
- EDIT_ladder_L6: dirs=26, dev pooled rel. err=0.0256, cos=0.99999, dev MLP projected=0.6883, edited=0.6883
- EDIT_ladder_L7: dirs=14, dev pooled rel. err=0.0107, cos=1.0, dev MLP projected=0.6787, edited=0.6787
- EDIT_ladder_L8: dirs=12, dev pooled rel. err=0.0095, cos=1.0, dev MLP projected=0.6834, edited=0.6834
- EDIT_ladder_L9: dirs=20, dev pooled rel. err=0.0173, cos=1.0, dev MLP projected=0.6729, edited=0.6729
- ITERATIVE_MLP_ladL10_L10_dev_r150: 25 rounds, dev MLP retention 0.3913, linear 0.0555
- ITERATIVE_MLP_ladL11_L11_dev_r150: 26 rounds, dev MLP retention 0.3917, linear 0.0519
- ITERATIVE_MLP_ladL12_L12_dev_r150: 6 rounds, dev MLP retention 0.3366, linear 0.0633
- ITERATIVE_MLP_ladL1_L1_dev_r150: 133 rounds, dev MLP retention 0.3878, linear -0.9535
- ITERATIVE_MLP_ladL2_L2_dev_r150: 132 rounds, dev MLP retention 0.3683, linear -0.2863
- ITERATIVE_MLP_ladL3_L3_dev_r150: 150 rounds, dev MLP retention 0.4823, linear -0.0824
- ITERATIVE_MLP_ladL4_L4_dev_r150: 141 rounds, dev MLP retention 0.396, linear -0.08
- ITERATIVE_MLP_ladL5_L5_dev_r150: 48 rounds, dev MLP retention 0.3881, linear 0.0059
- ITERATIVE_MLP_ladL6_L6_dev_r150: 26 rounds, dev MLP retention 0.3998, linear -0.0001
- ITERATIVE_MLP_ladL7_L7_dev_r150: 14 rounds, dev MLP retention 0.3919, linear 0.0091
- ITERATIVE_MLP_ladL8_L8_dev_r150: 12 rounds, dev MLP retention 0.3979, linear 0.035
- ITERATIVE_MLP_ladL9_L9_dev_r150: 20 rounds, dev MLP retention 0.3908, linear 0.0208
