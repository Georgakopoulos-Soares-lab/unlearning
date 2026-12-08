# Per-layer linear-probe test AUROC

Frozen mean-pooled features, L2 logistic regression (L2 picked on dev macro-F1). Layer 0 = token embeddings; layer i = output of block i (last has final RMSNorm). splice_reconstructed is 3-class (macro one-vs-rest AUROC).

## confine_md_r3

| layer | phage_fragments | emp_H3 |
|---|---|---|
| 0 | 0.888 | 0.879 |
| 1 | 0.904 | 0.907 |
| 2 | 0.930 | 0.924 |
| 3 | 0.936 | 0.923 |
| 4 | 0.927 | 0.920 |
| 5 | 0.915 | 0.917 |
| 6 | 0.913 | 0.915 |
| 7 | 0.895 | 0.904 |
| 8 | 0.892 | 0.900 |
| 9 | 0.890 | 0.899 |
| 10 | 0.885 | 0.896 |
| 11 | 0.883 | 0.887 |
| 12 | 0.880 | 0.884 |
| **best (layer)** | **0.936** (L3) | **0.924** (L2) |
