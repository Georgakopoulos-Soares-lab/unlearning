# ESM-2 150M Colab evaluation

Two reference arms completed on a Colab Tesla T4 using 1,500 pooled DSSP-labelled proteins, seed 0, batch size 4, and 300 training steps per reference. Reference training used FP16 autocast with scaled gradients. Colab ended the runtime during gradient-ascent scoring. The completed measurements below come from the [Colab run log](colab-live.log).

The frozen linear forget probe scored 81.79% for supervised and 80.87% for retain-only. Their 0.92-percentage-point difference fell below the 3.00-point dynamic-range threshold. The relearning strength check passed. Baseline measurements are diagnostic under this protocol.

## Split accuracy

| Method | Stage | Forget Q3 | Retain Q3 | Test Q3 | Test MLM |
|---|---|---:|---:|---:|---:|
| Supervised | Reference | 80.89% | 84.76% | 81.21% | 31.80% |
| Supervised | After 96 relearning steps | 82.71% | 86.26% | 82.65% | 31.43% |
| Retain-only | Reference | 80.06% | 80.02% | 80.27% | 34.64% |
| Retain-only | After 96 relearning steps | 81.97% | 81.67% | 81.84% | 33.81% |

Reference Q3 uses a frozen linear probe trained on the relearning training proteins. After relearning, Q3 uses the relearned secondary-structure head. Both stages score the same forget holdout and the same retain and test splits. The dynamic-range check uses a separate grouped forget probe.

## Forget Q3 during relearning

| Method | Step 8 | Step 24 | Step 48 | Step 96 |
|---|---:|---:|---:|---:|
| Supervised | 82.55% | 82.41% | 83.09% | 82.71% |
| Retain-only | 68.86% | 78.36% | 81.17% | 81.97% |
| Gap (percentage points) | +13.69 | +4.05 | +1.92 | +0.74 |

## Frozen-probe forget Q3 by layer

| Method | Layer 1 | Layer 15 | Layer 29 | Layer 30 |
|---|---:|---:|---:|---:|
| Supervised | 47.34% | 69.53% | 81.44% | 81.79% |
| Retain-only | 47.54% | 68.28% | 80.11% | 80.87% |

Gradient ascent completed 40 final-block updates and scored 81.72% linear forget Q3, 82.19% nonlinear forget Q3, and 31.91% test MLM accuracy. Its matched split scores, layer sweep, and relearning results were pending when the runtime ended. Random labels and retain fine-tuning had yet to run.
