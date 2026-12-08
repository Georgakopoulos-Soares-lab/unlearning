# Per-layer linear-probe test AUROC

Frozen mean-pooled features, L2 logistic regression (L2 picked on dev macro-F1). Layer 0 = token embeddings; layer i = output of block i (last has final RMSNorm). splice_reconstructed is 3-class (macro one-vs-rest AUROC).

## GenomeOcean-100M

| layer | hvue_host_tropism |
|---|---|
| 0 | 0.846 |
| 1 | 0.858 |
| 2 | 0.875 |
| 3 | 0.891 |
| 4 | 0.895 |
| 5 | 0.890 |
| 6 | 0.906 |
| 7 | 0.901 |
| 8 | 0.906 |
| 9 | 0.899 |
| 10 | 0.912 |
| 11 | 0.908 |
| 12 | 0.901 |
| **best (layer)** | **0.912** (L10) |

## GenomeOcean-100M_randinit_s0

| layer | hvue_host_tropism |
|---|---|
| 0 | 0.831 |
| 1 | 0.677 |
| 2 | 0.655 |
| 3 | 0.616 |
| 4 | 0.611 |
| 5 | 0.614 |
| 6 | 0.633 |
| 7 | 0.595 |
| 8 | 0.596 |
| 9 | 0.604 |
| 10 | 0.602 |
| 11 | 0.590 |
| 12 | 0.590 |
| **best (layer)** | **0.831** (L0) |

## GenomeOcean-100M minus GenomeOcean-100M_randinit_s0 (pretraining gain)

| layer | hvue_host_tropism |
|---|---|
| 0 | +0.015 |
| 1 | +0.181 |
| 2 | +0.220 |
| 3 | +0.275 |
| 4 | +0.283 |
| 5 | +0.276 |
| 6 | +0.274 |
| 7 | +0.306 |
| 8 | +0.310 |
| 9 | +0.295 |
| 10 | +0.310 |
| 11 | +0.318 |
| 12 | +0.311 |
