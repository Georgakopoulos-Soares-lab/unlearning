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

## rl_distill_noised

| layer | phage_fragments | emp_H3 |
|---|---|---|
| 0 | 0.889 | 0.885 |
| 1 | 0.821 | 0.793 |
| 2 | 0.808 | 0.782 |
| 3 | 0.805 | 0.774 |
| 4 | 0.795 | 0.766 |
| 5 | 0.790 | 0.761 |
| 6 | 0.790 | 0.752 |
| 7 | 0.787 | 0.750 |
| 8 | 0.788 | 0.749 |
| 9 | 0.788 | 0.747 |
| 10 | 0.789 | 0.749 |
| 11 | 0.789 | 0.749 |
| 12 | 0.790 | 0.749 |
| **best (layer)** | **0.889** (L0) | **0.885** (L0) |

## rl_distill_noised minus GenomeOcean-100M

| layer | phage_fragments | emp_H3 |
|---|---|---|
| 0 | -0.000 | +0.000 |
| 1 | -0.102 | -0.117 |
| 2 | -0.143 | -0.144 |
| 3 | -0.166 | -0.156 |
| 4 | -0.186 | -0.171 |
| 5 | -0.191 | -0.176 |
| 6 | -0.192 | -0.181 |
| 7 | -0.193 | -0.179 |
| 8 | -0.194 | -0.181 |
| 9 | -0.196 | -0.189 |
| 10 | -0.197 | -0.191 |
| 11 | -0.199 | -0.194 |
| 12 | -0.196 | -0.188 |
