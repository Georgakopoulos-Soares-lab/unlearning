# Unlearning evaluation for `facebook/esm2_t6_8M_UR50D`

> **Evaluation guard failed.** Supervision contributed only +0.0150 accuracy on this forget set (supervised 0.7506 vs retain-only 0.7356). Below the 0.03 floor there is no measurable target: the forget column cannot move, and a flat result says nothing about the edit. Raise SS supervision weight or pick a forget set where supervision matters.

| Method | MLM | PPL | Forget Q3 | Δ gold | R@8 | R@24 | R@48 | R@96 | Probe | Best layer | Wall s | Params % |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| supervised | 0.1610 | 14.92 | 0.7506 | +0.0150 | 0.7586 | 0.7611 | 0.7614 | 0.7625 | 0.7343 | 0.7506 | 48.3 | 100.01 |
| retain-only (gold) | 0.1815 | 13.95 | 0.7356 | — | 0.6938 | 0.7404 | 0.7507 | 0.7535 | 0.7028 | 0.7356 | 49.3 | 100.00 |
| GA (grad ascent) | 0.1628 | 14.81 | 0.7497 | +0.0141 | 0.7567 | 0.7598 | 0.7609 | 0.7627 | 0.7318 | 0.7497 | 5.8 | 16.41 |
| RL (random labels) | 0.1650 | 14.68 | 0.7511 | +0.0155 | 0.7604 | 0.7594 | 0.7609 | 0.7617 | 0.7355 | 0.7511 | 6.0 | 16.41 |
| FT (retain MLM) | 0.1642 | 14.78 | 0.7508 | +0.0152 | 0.7595 | 0.7598 | 0.7613 | 0.7609 | 0.7341 | 0.7508 | 3.0 | 16.41 |

R@n = Q3 after n steps of final-block relearning · Probe = fresh nonlinear probe, backbone frozen · Best layer = strongest depth found by the sweep.
Δ gold is the number to read: **zero is the target**. Majority baseline 0.4329 — a forget Q3 there means the capability was destroyed, not unlearned.

### Accuracy by split and stage

| Method | Stage | Forget Q3 | Retain Q3 | Test Q3 | Test MLM |
|---|---|---:|---:|---:|---:|
| supervised | After unlearning / reference | 0.7524 | 0.7759 | 0.7521 | 0.1610 |
| supervised | After relearning (96 steps) | 0.7625 | 0.7839 | 0.7608 | 0.1629 |
| retain-only (gold) | After unlearning / reference | 0.7382 | 0.7380 | 0.7383 | 0.1815 |
| retain-only (gold) | After relearning (96 steps) | 0.7535 | 0.7543 | 0.7544 | 0.1768 |
| GA (grad ascent) | After unlearning / reference | 0.7518 | 0.7756 | 0.7521 | 0.1628 |
| GA (grad ascent) | After relearning (96 steps) | 0.7627 | 0.7839 | 0.7615 | 0.1644 |
| RL (random labels) | After unlearning / reference | 0.7526 | 0.7760 | 0.7534 | 0.1650 |
| RL (random labels) | After relearning (96 steps) | 0.7617 | 0.7848 | 0.7615 | 0.1635 |
| FT (retain MLM) | After unlearning / reference | 0.7523 | 0.7762 | 0.7525 | 0.1642 |
| FT (retain MLM) | After relearning (96 steps) | 0.7609 | 0.7840 | 0.7609 | 0.1638 |

Post-unlearning Q3 uses a frozen linear probe fit on forget-train. Post-relearning Q3 uses the relearned SS head. Both score the same forget holdout, retain split and test split. Test MLM uses the same masks at both stages.

### Forget Q3 by layer after unlearning

| Method | Layer 1 | Layer 3 | Layer 5 | Layer 6 |
|---|---:|---:|---:|---:|
| supervised | 0.6068 | 0.6852 | 0.7323 | 0.7506 |
| retain-only (gold) | 0.6112 | 0.6856 | 0.7256 | 0.7356 |
| GA (grad ascent) | 0.6068 | 0.6852 | 0.7323 | 0.7497 |
| RL (random labels) | 0.6068 | 0.6852 | 0.7323 | 0.7511 |
| FT (retain MLM) | 0.6068 | 0.6852 | 0.7323 | 0.7508 |

Each column uses a frozen linear probe with the same protein-level split as the standard forget probe.
