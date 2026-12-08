# Per-layer linear-probe test AUROC

Frozen mean-pooled features, L2 logistic regression (L2 picked on dev macro-F1). Layer 0 = token embeddings; layer i = output of block i (last has final RMSNorm). splice_reconstructed is 3-class (macro one-vs-rest AUROC).

## lpd_ret5

| layer | phage_fragments | emp_H3 |
|---|---|---|
| 0 | 0.680 | 0.884 |
| 1 | 0.747 | 0.883 |
| 2 | 0.813 | 0.881 |
| 3 | 0.804 | 0.876 |
| 4 | 0.803 | 0.875 |
| 5 | 0.798 | 0.871 |
| 6 | 0.797 | 0.867 |
| 7 | 0.777 | 0.862 |
| 8 | 0.772 | 0.862 |
| 9 | 0.768 | 0.861 |
| 10 | 0.765 | 0.860 |
| 11 | 0.766 | 0.857 |
| 12 | 0.714 | 0.841 |
| **best (layer)** | **0.813** (L2) | **0.884** (L0) |
