# ESM-2 8M Unlearning Evaluation on Pooled DSSP Data

28 November 2026 · Google Colab Tesla T4

Both reference models completed training and scoring. The supervised reference gained **1.50 percentage points** over retain-only on the linear Q3 probe, below the **3.00-point** minimum. The relearning check passed. The evaluator exited with code 2 at the dynamic-range check and skipped the planned unlearning baselines. [Executed notebook](colab/esm2-8m-pooled-dssp-executed.ipynb) · [Run log](colab/run.log)

## Corpus and protocol

The run used a random split of the first 1,500 usable records from `data/cb513/default-train.jsonl`, the pooled 10,792-row Proteinea export. The export supplies DSSP Q3 labels. The canonical CB513 benchmark contains 513 sequences. [Proteinea export](https://huggingface.co/datasets/proteinea/secondary_structure_prediction) · [CB513 distribution](https://www.compbio.dundee.ac.uk/jpred/legacy/data/)

| Corpus measure | Value |
| --- | ---: |
| Sequences and residues | 1,500 / 360,386 |
| Median length and range | 199 / 20–1,267 |
| Q3 balance, helix / strand / coil | 35.51% / 22.37% / 42.12% |
| Retain / forget / test sequences | 1,125 / 150 / 225 |
| Corpus majority / forget majority | 42.12% / 42.71% |
| Forget sequences for relearning / scoring | 90 / 60 |
| Exact sequence duplicates across forget and retain | 0 |

Family overlap was **unmeasured** because the records lack family annotations. Random splitting allows homologous sequences to cross partitions. Six sequences exceeded the model input cap of 1,022 residues. Relative to the rebuilt 400-sequence synthetic corpus, strand content was higher here at 22.37% versus 12.07%. The older 650M Colab synthetic runs used a different generator with 39.50% strand content. [Synthetic Colab report](../colab-gpu/esm2-650m-run-report.md)

The run used `facebook/esm2_t6_8M_UR50D`, seed 0, batch size 8, and 300 steps per reference. Both references used the same masked language modeling (MLM) batches. The supervised reference added a secondary-structure loss with weight 10. The uploaded subset matched the local split input and passed a SHA-256 check in Colab.

## Reference scores

| Reference | Test MLM accuracy | Test MLM pseudo-perplexity | Linear Q3 | Nonlinear Q3 | Best layer Q3 | Training time |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Supervised | 16.10% | 14.92 | 75.06% | 73.43% | 75.06% (layer 6) | 48.3 s |
| Retain-only | 18.15% | 13.95 | 73.56% | 70.28% | 73.56% (layer 6) | 49.3 s |

Q3 probes use the forget split with sequence-level holdouts. The linear probe’s majority baseline was 43.29% for both references. The nonlinear probe showed a 3.15-point gap. The dynamic-range check uses the linear probe, where the gap was 1.50 points.

## Relearning on the forget split

| Reference | Step 8 | Step 24 | Step 48 | Step 96 |
| --- | ---: | ---: | ---: | ---: |
| Supervised | 75.86% | 76.11% | 76.14% | 76.25% |
| Retain-only | 69.38% | 74.04% | 75.07% | 75.35% |
| Supervised minus retain-only | +6.48 pp | +2.07 pp | +1.07 pp | +0.90 pp |

Retain-only reached 75.35% at step 96, 32.40 points above its relearning majority baseline. Both layer sweeps peaked at layer 6.

## Discussion

Secondary structure was already readily decodable from the retain-only reference. Its linear Q3 accuracy was 30.27 percentage points above the probe’s majority baseline. Adding DSSP supervision improved linear Q3 by 1.50 points, which fell short of the protocol’s 3.00-point minimum. The larger nonlinear gain of 3.15 points shows that the observed separation depended on the probe. The evaluator gates the baseline comparison on the linear probe, so the run provides evidence about the reference pair and stops before measuring unlearning effectiveness.

The relearning curve shows how the timing of the audit changes what it can detect. The supervised reference led by 6.48 points after eight steps, and the lead narrowed to 0.90 points by step 96 as the retain-only reference caught up. The final checkpoint alone would therefore miss most of the early separation. These curves describe how the two references respond to additional labeled examples and motivate keeping early and late checkpoints in the audit.

The supervised reference also had lower test MLM accuracy and higher pseudo-perplexity. On this run, a gain in secondary-structure accuracy coincided with weaker masked-token prediction. The comparison used one seed and a random split of a pooled DSSP export. Family overlap was unmeasured, which limits conclusions about generalization across protein families. A follow-up evaluation could estimate uncertainty across seeds and use a family-held-out test to assess that generalization. A comparison of unlearning methods would first need a reference pair that clears the existing evaluation checks. [Run log](colab/run.log) · [Evaluation design](../../DECISION-UNLEARNING.md)

## Saved artifacts

Both downloaded reference checkpoints were verified. The supervised checkpoint includes its secondary-structure head.

[Training costs](colab/checkpoints/costs.json) · [Evaluation exit code](colab/evaluation-exit-code.txt)

The model weight files remain in local storage.
