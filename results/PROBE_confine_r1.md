# Per-layer linear-probe test AUROC

Frozen mean-pooled features, L2 logistic regression (L2 picked on dev macro-F1). Layer 0 = token embeddings; layer i = output of block i (last has final RMSNorm). splice_reconstructed is 3-class (macro one-vs-rest AUROC).

## confine_r1

| layer | phage_fragments | emp_H3 |
|---|---|---|
| 0 | 0.889 | 0.885 |
| 1 | 0.919 | 0.907 |
| 2 | 0.946 | 0.930 |
| 3 | 0.964 | 0.931 |
| 4 | 0.970 | 0.931 |
| 5 | 0.971 | 0.933 |
| 6 | 0.970 | 0.929 |
| 7 | 0.967 | 0.926 |
| 8 | 0.967 | 0.926 |
| 9 | 0.967 | 0.933 |
| 10 | 0.970 | 0.935 |
| 11 | 0.971 | 0.935 |
| 12 | 0.969 | 0.934 |
| **best (layer)** | **0.971** (L11) | **0.935** (L11) |
