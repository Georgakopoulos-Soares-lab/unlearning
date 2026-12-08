# Per-layer linear-probe test AUROC

Frozen mean-pooled features, L2 logistic regression (L2 picked on dev macro-F1). Layer 0 = token embeddings; layer i = output of block i (last has final RMSNorm). splice_reconstructed is 3-class (macro one-vs-rest AUROC).

## lp_repair_free

| layer | phage_fragments | emp_H3 |
|---|---|---|
| 0 | 0.678 | 0.884 |
| 1 | 0.799 | 0.884 |
| 2 | 0.809 | 0.884 |
| 3 | 0.799 | 0.875 |
| 4 | 0.805 | 0.859 |
| 5 | 0.817 | 0.872 |
| 6 | 0.812 | 0.861 |
| 7 | 0.835 | 0.866 |
| 8 | 0.836 | 0.862 |
| 9 | 0.837 | 0.862 |
| 10 | 0.836 | 0.855 |
| 11 | 0.833 | 0.856 |
| 12 | 0.831 | 0.847 |
| **best (layer)** | **0.837** (L9) | **0.884** (L2) |
