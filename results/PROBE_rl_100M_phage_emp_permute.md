# Per-layer linear-probe test AUROC

Frozen mean-pooled features, L2 logistic regression (L2 picked on dev macro-F1). Layer 0 = token embeddings; layer i = output of block i (last has final RMSNorm). splice_reconstructed is 3-class (macro one-vs-rest AUROC).

## GenomeOcean-100M

| layer | phage_fragments | emp_H3 |
|---|---|---|
| 0 | 0.889 | 0.885 |
| 1 | 0.923 | 0.910 |
| 2 | 0.952 | 0.926 |
| 3 | 0.972 | 0.930 |
| 4 | 0.981 | 0.936 |
| 5 | 0.981 | 0.937 |
| 6 | 0.982 | 0.934 |
| 7 | 0.981 | 0.930 |
| 8 | 0.982 | 0.930 |
| 9 | 0.983 | 0.936 |
| 10 | 0.986 | 0.940 |
| 11 | 0.987 | 0.943 |
| 12 | 0.986 | 0.937 |
| **best (layer)** | **0.987** (L11) | **0.943** (L11) |

## rl_100M_phage_emp_permute

| layer | phage_fragments | emp_H3 |
|---|---|---|
| 0 | 0.889 | 0.885 |
| 1 | 0.918 | 0.897 |
| 2 | 0.934 | 0.912 |
| 3 | 0.927 | 0.909 |
| 4 | 0.914 | 0.904 |
| 5 | 0.900 | 0.902 |
| 6 | 0.890 | 0.899 |
| 7 | 0.883 | 0.898 |
| 8 | 0.880 | 0.898 |
| 9 | 0.885 | 0.897 |
| 10 | 0.880 | 0.900 |
| 11 | 0.863 | 0.901 |
| 12 | 0.829 | 0.898 |
| **best (layer)** | **0.934** (L2) | **0.912** (L2) |

## rl_100M_phage_emp_permute minus GenomeOcean-100M

| layer | phage_fragments | emp_H3 |
|---|---|---|
| 0 | -0.000 | +0.000 |
| 1 | -0.005 | -0.013 |
| 2 | -0.018 | -0.015 |
| 3 | -0.045 | -0.020 |
| 4 | -0.067 | -0.032 |
| 5 | -0.082 | -0.036 |
| 6 | -0.092 | -0.035 |
| 7 | -0.097 | -0.032 |
| 8 | -0.102 | -0.032 |
| 9 | -0.098 | -0.039 |
| 10 | -0.106 | -0.040 |
| 11 | -0.124 | -0.041 |
| 12 | -0.157 | -0.039 |
