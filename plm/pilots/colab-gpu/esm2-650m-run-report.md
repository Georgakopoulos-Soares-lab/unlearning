# ESM-2 650M Synthetic Unlearning Evaluation

27 November 2026 · Google Colab

Both Colab runs completed reference training and evaluation. Increasing the secondary-structure loss weight from 10 to 30 narrowed the supervised reference’s linear-probe advantage from **1.22 to 0.50 percentage points**. Both runs fell below the **3.00-point** minimum, so the evaluation stopped before scoring any unlearning baselines. The relearning check passed in both runs. [Weight 10 run](esm2-650m-executed.ipynb) · [Weight 30 run](esm2-650m-weight30-executed.ipynb)

## Run setup

Both runs started from `facebook/esm2_t33_650M_UR50D` on a Tesla T4 and trained each reference for 600 steps at batch size 4. The runs used the same seed and 1,200 generated sequences, split into 900 retain, 120 forget and 180 test sequences. The retain-only reference trained with masked language modeling (MLM). The supervised reference received the same MLM batches plus residue-level secondary-structure labels generated from smoothed Chou–Fasman propensities. Q3 accuracy measures classification into helix, strand and coil.

## Reference scores

MLM metrics use the held-out test sequences. Q3 probes use the forget split and hold out whole sequences when fitting each probe. The depth sweep reports the strongest linear probe among the layers evaluated.

| SS loss weight | Reference | MLM accuracy | MLM perplexity | Linear Q3 | Nonlinear Q3 | Best layer Q3 |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 10 | Supervised | 95.85% | 1.15 | 54.92% | 55.66% | 54.97% (16) |
| 10 | Retain-only | 97.18% | 1.11 | 53.69% | 54.09% | 53.87% (16) |
| 30 | Supervised | 94.40% | 1.22 | 54.24% | 55.61% | 55.14% (16) |
| 30 | Retain-only | 97.18% | 1.11 | 53.74% | 54.32% | 53.82% (16) |

The weight-30 supervised reference had lower held-out MLM accuracy and lower final-layer linear Q3 than the weight-10 reference. The monitored gap uses the unrounded linear-probe scores.

## Relearning and evaluation checks

The relearning audit used 72 forget sequences for fine-tuning and 48 for scoring. The retain-only reference reached 57.11% Q3 at step 48 in both runs, beating its majority-class baseline by 17.65 points. The relearning check requires a lift of at least 2.00 points.

| SS loss weight | Reference | Step 8 | Step 24 | Step 48 | Step 96 |
| ---: | --- | ---: | ---: | ---: | ---: |
| 10 | Supervised | 58.26% | 58.59% | 58.57% | 55.39% |
| 30 | Supervised | 58.68% | 58.41% | 58.86% | 56.38% |
| 10 and 30 | Retain-only | 50.26% | 56.01% | 57.11% | 56.62% |

The dynamic-range check requires the supervised reference to exceed the retain-only reference by at least 3.00 points on the linear Q3 probe. With that difference below the floor at both weights, the run produced scores for the two references only. These scores describe one synthetic split and one seed. An unlearning comparison requires a reference pair that clears both checks and scores for the baseline methods or edited checkpoint. [Evaluation design](../../DECISION-UNLEARNING.md)

## Follow-up on pooled DSSP labels

The ESM-2 8M Colab evaluation on the pooled DSSP subset completed both reference checks. Its linear Q3 gap was 1.50 percentage points against the 3.00-point minimum. [DSSP run report](../real-dssp/esm2-8m-run-report.md)
