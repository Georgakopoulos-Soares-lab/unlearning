# Per-layer linear-probe test AUROC

Frozen mean-pooled features, L2 logistic regression (L2 picked on dev macro-F1). Layer 0 = token embeddings; layer i = output of block i (last has final RMSNorm). splice_reconstructed is 3-class (macro one-vs-rest AUROC).

## confine_md_r2

| layer | phage_fragments | emp_H3 |
|---|---|---|
| 0 | 0.888 | 0.885 |
| 1 | 0.893 | 0.908 |
| 2 | 0.934 | 0.925 |
| 3 | 0.934 | 0.927 |
| 4 | 0.926 | 0.922 |
| 5 | 0.915 | 0.916 |
| 6 | 0.912 | 0.918 |
| 7 | 0.910 | 0.911 |
| 8 | 0.909 | 0.909 |
| 9 | 0.904 | 0.899 |
| 10 | 0.908 | 0.890 |
| 11 | 0.903 | 0.890 |
| 12 | 0.892 | 0.894 |
| **best (layer)** | **0.934** (L2) | **0.927** (L3) |
