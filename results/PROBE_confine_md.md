# Per-layer linear-probe test AUROC

Frozen mean-pooled features, L2 logistic regression (L2 picked on dev macro-F1). Layer 0 = token embeddings; layer i = output of block i (last has final RMSNorm). splice_reconstructed is 3-class (macro one-vs-rest AUROC).

## confine_md

| layer | phage_fragments | emp_H3 |
|---|---|---|
| 0 | 0.889 | 0.885 |
| 1 | 0.921 | 0.909 |
| 2 | 0.947 | 0.928 |
| 3 | 0.953 | 0.932 |
| 4 | 0.947 | 0.930 |
| 5 | 0.944 | 0.928 |
| 6 | 0.936 | 0.923 |
| 7 | 0.929 | 0.920 |
| 8 | 0.924 | 0.923 |
| 9 | 0.923 | 0.923 |
| 10 | 0.922 | 0.920 |
| 11 | 0.919 | 0.913 |
| 12 | 0.912 | 0.913 |
| **best (layer)** | **0.953** (L3) | **0.932** (L3) |
