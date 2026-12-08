# Per-layer linear-probe test AUROC

Frozen mean-pooled features, L2 logistic regression (L2 picked on dev macro-F1). Layer 0 = token embeddings; layer i = output of block i (last has final RMSNorm). splice_reconstructed is 3-class (macro one-vs-rest AUROC).

## ld_self

| layer | phage_fragments | emp_H3 |
|---|---|---|
| 0 | 0.889 | 0.885 |
| 1 | 0.922 | 0.909 |
| 2 | 0.952 | 0.928 |
| 3 | 0.972 | 0.931 |
| 4 | 0.980 | 0.939 |
| 5 | 0.981 | 0.937 |
| 6 | 0.981 | 0.933 |
| 7 | 0.978 | 0.929 |
| 8 | 0.979 | 0.931 |
| 9 | 0.982 | 0.937 |
| 10 | 0.984 | 0.942 |
| 11 | 0.983 | 0.944 |
| 12 | 0.980 | 0.943 |
| **best (layer)** | **0.984** (L10) | **0.944** (L11) |
