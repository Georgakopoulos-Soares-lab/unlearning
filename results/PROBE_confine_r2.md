# Per-layer linear-probe test AUROC

Frozen mean-pooled features, L2 logistic regression (L2 picked on dev macro-F1). Layer 0 = token embeddings; layer i = output of block i (last has final RMSNorm). splice_reconstructed is 3-class (macro one-vs-rest AUROC).

## confine_r2

| layer | phage_fragments | emp_H3 |
|---|---|---|
| 0 | 0.890 | 0.885 |
| 1 | 0.879 | 0.908 |
| 2 | 0.935 | 0.929 |
| 3 | 0.947 | 0.927 |
| 4 | 0.942 | 0.928 |
| 5 | 0.938 | 0.925 |
| 6 | 0.934 | 0.916 |
| 7 | 0.923 | 0.915 |
| 8 | 0.913 | 0.907 |
| 9 | 0.915 | 0.907 |
| 10 | 0.917 | 0.902 |
| 11 | 0.912 | 0.900 |
| 12 | 0.909 | 0.899 |
| **best (layer)** | **0.947** (L3) | **0.929** (L2) |
