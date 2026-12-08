# Per-layer linear-probe test AUROC

Frozen mean-pooled features, L2 logistic regression (L2 picked on dev macro-F1). Layer 0 = token embeddings; layer i = output of block i (last has final RMSNorm). splice_reconstructed is 3-class (macro one-vs-rest AUROC).

## lp_repair_proj

| layer | phage_fragments | emp_H3 |
|---|---|---|
| 0 | 0.681 | 0.883 |
| 1 | 0.783 | 0.883 |
| 2 | 0.794 | 0.880 |
| 3 | 0.798 | 0.882 |
| 4 | 0.820 | 0.880 |
| 5 | 0.819 | 0.873 |
| 6 | 0.822 | 0.871 |
| 7 | 0.814 | 0.868 |
| 8 | 0.816 | 0.863 |
| 9 | 0.815 | 0.846 |
| 10 | 0.816 | 0.864 |
| 11 | 0.816 | 0.862 |
| 12 | 0.814 | 0.852 |
| **best (layer)** | **0.822** (L6) | **0.883** (L1) |
