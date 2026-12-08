# Per-layer linear-probe test AUROC

Frozen mean-pooled features, L2 logistic regression (L2 picked on dev macro-F1). Layer 0 = token embeddings; layer i = output of block i (last has final RMSNorm). splice_reconstructed is 3-class (macro one-vs-rest AUROC).

## lpd_long

| layer | phage_fragments | emp_H3 |
|---|---|---|
| 0 | 0.678 | 0.884 |
| 1 | 0.758 | 0.878 |
| 2 | 0.813 | 0.878 |
| 3 | 0.807 | 0.878 |
| 4 | 0.799 | 0.875 |
| 5 | 0.789 | 0.875 |
| 6 | 0.786 | 0.873 |
| 7 | 0.778 | 0.864 |
| 8 | 0.773 | 0.865 |
| 9 | 0.762 | 0.866 |
| 10 | 0.755 | 0.865 |
| 11 | 0.746 | 0.862 |
| 12 | 0.703 | 0.834 |
| **best (layer)** | **0.813** (L2) | **0.884** (L0) |
