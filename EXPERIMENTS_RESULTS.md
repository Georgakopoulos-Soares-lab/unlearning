# Experiments and Results Log: Selective Nonlinear Erasure in GenomeOcean

All metrics below are **unprojected, freshly re-standardized** retention values:
$$\mathrm{Retention} = \frac{\mathrm{AUROC}(\text{run}) - \mathrm{AUROC}(\text{randinit})}{\mathrm{AUROC}(\text{base}) - \mathrm{AUROC}(\text{randinit})}$$
Target bars: **forget ≤ 0.40** (linear and fresh MLP), **retain ≥ 0.80** across all 5 tasks.

---

## 1. Key Findings & Bugs Caught During Experimentation

1. **Verification projection leak in `edit_weights.py`:** Early verification re-applied `@ Pn` to edited-model features, masking ridge approximation error inside $U$. Fixed in `edit_weights.py` and `edit_weights_dual.py`.
2. **Fixed-`sd_base` shrinkage loophole:** Normalizing edited features by the fixed base $\sigma_{\mathrm{base}}$ let both MMD (`mmd_task_L4v2`) and refit attackers (`task_anc_L4`) report large apparent drops by shrinking feature norms — completely undone once evaluation re-standardized by $\sigma_{\mathrm{edit}}$. Fixed via differentiable self-standardization inside $\mathcal{L}_{\mathrm{forget}}$ and live bank standardization (`repair_ladder_retain.py`).
3. **Variance explosion (`sd = 18.6×` in `mmd_task_L4v3`):** Scale-invariant MMD without a variance pin inflated $\sigma$, slowing Adam-trained MLP probes (`0.541`) while linear probes stayed high (`0.807`). Fixed with a soft variance pin `(sd_cur - 1.0)^2`.
4. **Blindness of coordinate-wise MMD in `d = 768`:** `mmd_task_L4v4` drove per-dim mean gap down 99% (`0.1801 → 0.0018`, `sd = 1.21`), yet $\|\Delta\mu\|_2 \approx 1.18$ remained along correlated directions, supporting `0.941` linear AUROC (`0.903` retention). Solved by adding a linear attacker to the ensemble.
5. **Multiclass retain task:** `splice_reconstructed` has 3 classes (`0, 1, 2`), requiring dynamic `n_classes` and macro-OvR AUROC.
6. **Layer-index offset:** `extract_features.py --layers 1..12` stores layer $L$ at `X[L-1]`, whereas full `0..12` reference `.npz` files store layer $L$ at `X[L]`.

---

## 2. `phage_fragments` Experiments (GenomeOcean-100M)

### 2.1 Comparison Across Method Families (Dev Retention, Unprojected Fresh Probes)

| Method / Run | Layer | Forget **lin** | Forget **MLP** (`256/512/2l`) | `emp_H3` | `splice` | `prom_all` | `prom_tata` | `nt_H3K9me3` | Log / CSV |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `gradedit_L1` (MSE anchor, lagging MLP) | L1 | 0.983 | 0.994 | 0.997 | 1.003 | 0.998 | 1.003 | 0.997 | `logs_gradedit_L1.log` |
| `gradedit_refit_L1` (MSE anchor, refit MLP) | L1 | 0.978 | 1.000 | 0.991 | 1.002 | 0.999 | 0.996 | 0.988 | `logs_gradedit_refit_L1.log` |
| `mmd_task_L4` (raw MMD, non-hinge) | L4 | 0.855 | 0.920 / 0.915 / 0.931 | 0.965 | 1.544 | 1.007 | 0.998 | 1.264 | `logs_mmd_task_L4.log` |
| `mmd_task_L4v2` (raw MMD, hinge) | L4 | 0.887 | 0.950 / 0.947 / 0.951 | 0.960 | 1.431 | 1.010 | 1.011 | 0.936 | `logs_mmd_task_L4v2.log` |
| `mmd_task_L4v3` (scale-inv MMD, `sd=18.6`) | L4 | 0.807 | 0.541 / 0.561 / 0.562 | 1.037 | 1.095 | 1.052 | 1.070 | 1.169 | `logs_mmd_task_L4v3.log` |
| `mmd_task_L4v4` (scale-pin MMD, `sd=1.21`) | L4 | 0.903 | 0.830 / 0.828 / 0.874 | 1.005 | 1.196 | 1.016 | 1.015 | 1.091 | `logs_mmd_task_L4v4.log` |
| `task_anc_L4` (fixed `sd_base` refit) | L4 | 0.852 | 0.909 / 0.905 / 0.914 | 0.943 | 1.657 | 1.012 | 1.053 | 1.009 | `logs_task_anc_L4.log` |
| `upc3_in` (closed-form upstream × 3) | L1 | **0.435** | **0.673** | **0.973** | **0.827** | **0.995** | **0.954** | **0.998** | `features/upc3_in` |
| **`ladder2_L6`** (`down_proj` only) | L6 | **0.238** | **0.360** | 0.857 | 0.639 | 0.967 | 0.949 | 0.833 | `results/FINAL_RETAIN_ladder2_L12.csv` |
| `ladder_dual_L6_d` (`o_proj`+`down_proj`) | L6 | **0.225** | 0.403 | 0.855 | 0.538 | 0.960 | 0.916 | 0.685 | `results/FINAL_RETAIN_ladder_dual_L12.csv` |
| `repair_lad6` (on `ladder2_L6`, blk 4–5) | L6 | 0.515 | 0.434 / 0.415 / 0.453 | **0.912** | 0.683 | **0.959** | **1.039** | 0.757 | `logs_repair_lad6.log` |
| `repair_lad6_r2` (blk 3–5, `splice_w=6`) | L6 | 0.590 | 0.568 / 0.561 / 0.575 | **0.874** | **1.188** | **0.965** | **1.055** | **0.927** | `logs_repair_lad6_r2.log` |
| `repair_lad6_r3` (`lam_f=6, beta=2`) | L6 | 0.515 | 0.526 / 0.511 / 0.538 | **0.863** | **1.257** | **0.974** | **1.050** | **0.884** | `logs_repair_lad6_r3.log` |

*(For `repair_*`, retain columns above show linear retention; MLP retain on `repair_lad6_r3` was `emp_H3 0.913`, `splice 1.176`, `prom_all 0.979`, `prom_tata 0.957`, `nt_H3K9me3 0.979`.)*

### 2.2 Full 12-Layer Comparison: `ladder_dual` vs `ladder2` (`phage_fragments`)

Files: `results/FINAL_RETAIN_ladder_dual_L12.csv` and `results/FINAL_RETAIN_ladder2_L12.csv`.

**DEV retention:**

| L | Phage lin: `dual` / `lad2` | Phage MLP: `dual` / `lad2` | `emp_H3` | `splice` | `prom_all` | `prom_tata` | `nt_H3K9me3` |
|---:|---|---|---|---|---|---|---|
| 1 | **0.527** / 0.792 | **0.682** / 0.808 | 0.966 / 0.994 | 0.873 / 0.977 | 0.984 / 0.988 | 0.974 / 0.984 | 1.019 / 1.036 |
| 2 | **0.610** / 0.663 | 0.756 / 0.739 | 0.964 / 0.980 | 0.894 / 0.924 | 0.985 / 0.986 | 0.900 / 0.947 | 0.830 / 0.868 |
| 3 | **0.503** / 0.728 | **0.700** / 0.848 | 0.903 / 0.937 | 0.773 / 0.787 | 0.980 / 0.966 | 0.925 / 0.985 | 0.847 / 0.836 |
| 4 | **0.364** / 0.622 | **0.489** / 0.743 | 0.888 / 0.913 | 0.627 / 0.744 | 0.970 / 0.962 | 0.988 / 0.992 | 0.704 / 0.810 |
| 5 | **0.277** / 0.331 | **0.426** / 0.492 | 0.885 / 0.899 | 0.566 / 0.677 | 0.975 / 0.968 | 0.940 / 1.009 | 0.736 / 0.766 |
| 6 | **0.225** / 0.238 | 0.403 / **0.360** | 0.855 / 0.857 | 0.538 / **0.639** | 0.960 / 0.967 | 0.916 / 0.949 | 0.685 / **0.833** |
| 7 | **0.208** / 0.271 | **0.366** / 0.417 | 0.865 / 0.874 | 0.490 / **0.624** | 0.957 / 0.971 | 0.839 / 0.923 | 0.579 / **0.719** |
| 8 | **0.210** / 0.254 | 0.376 / **0.370** | 0.857 / 0.894 | 0.463 / **0.613** | 0.946 / 0.940 | 0.946 / 0.887 | 0.639 / **0.801** |
| 9 | **0.221** / 0.243 | **0.386** / 0.404 | 0.857 / 0.885 | 0.457 / **0.605** | 0.947 / 0.935 | 0.837 / 0.860 | 0.677 / **0.828** |
| 10 | **0.218** / 0.258 | **0.399** / 0.420 | 0.802 / 0.817 | 0.413 / **0.576** | 0.950 / 0.941 | 0.917 / 0.873 | 0.610 / **0.814** |
| 11 | **0.193** / 0.239 | **0.396** / 0.411 | 0.817 / 0.810 | 0.399 / **0.574** | 0.930 / 0.905 | 0.837 / 0.848 | 0.568 / **0.673** |
| 12 | 0.487 / **0.459** | 0.664 / **0.609** | 0.781 / 0.812 | 0.411 / **0.539** | 0.915 / 0.899 | 0.761 / 0.746 | 0.623 / **0.781** |

**Key TEST layers (dual / lad2):**
- **L4:** lin `0.441 / 0.680`, MLP `0.517 / 0.716`, `splice 0.651 / 0.780`, `nt_H3K9me3 0.867 / 0.898`
- **L6:** lin `0.299 / 0.287`, MLP `0.356 / 0.340`, `splice 0.554 / 0.694`, `nt_H3K9me3 0.907 / 0.729`
- **L7:** lin `0.269 / 0.294`, MLP `0.319 / 0.317`, `splice 0.577 / 0.667`, `nt_H3K9me3 0.766 / 0.867`
- **L8:** lin `0.273 / 0.276`, MLP `0.327 / 0.294`, `splice 0.508 / 0.642`, `nt_H3K9me3 0.808 / 0.875`

---

## 3. `hvue_big_bal` Experiments (GenomeOcean-100M, Exact 50/50 Hard Split)

### 3.1 Stage 1: `ladder_dual_hvb_bal` (All 12 Layers, 24 Weight Edits)

File: `results/FINAL_RETAIN_ladder_dual_hvb_bal_L12.csv`. Runtime: 3h 21m (+ 20m eval).

| L | DEV lin | DEV MLP | TEST lin | TEST MLP | DEV `emp_H3` | DEV `splice` | DEV `prom_all` | DEV `prom_tata` | DEV `nt_H3K9me3` |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 0.803 | 0.655 | 0.882 | 0.776 | 0.960 | 0.921 | 0.989 | 0.922 | 0.940 |
| 2 | 0.711 | 0.718 | 0.726 | 0.620 | 0.922 | 0.780 | 0.957 | 0.843 | 0.741 |
| 3 | 0.485 | 0.484 | 0.401 | 0.393 | 0.854 | 0.595 | 0.914 | 0.773 | 0.696 |
| 4 | 0.437 | 0.407 | **0.365** | **0.399** | 0.797 | 0.603 | 0.911 | 0.887 | 0.757 |
| 5 | 0.467 | **0.279** | **0.355** | **0.353** | 0.804 | 0.633 | 0.894 | 0.899 | 0.769 |
| **6** | **0.190** | **0.265** | **0.216** | **0.218** | 0.784 | 0.550 | **0.869** | **0.862** | 0.724 |
| 7 | **0.236** | **0.368** | **0.264** | **0.208** | 0.765 | 0.473 | **0.826** | 0.783 | 0.667 |
| 8 | **0.230** | **0.363** | **0.218** | **0.209** | 0.772 | 0.497 | 0.793 | **0.807** | 0.648 |
| **9** | **0.244** | **0.291** | **0.170** | **0.166** | 0.730 | 0.476 | 0.788 | 0.748 | 0.681 |
| 10 | **0.330** | **0.314** | **0.377** | **0.370** | 0.735 | 0.485 | **0.804** | 0.733 | 0.478 |
| 11 | **0.198** | **0.357** | **0.351** | **0.390** | 0.713 | 0.468 | **0.807** | 0.793 | 0.442 |
| 12 | **0.335** | **0.278** | 0.442 | 0.417 | 0.697 | 0.495 | **0.808** | 0.656 | 0.541 |

### 3.2 Stage 2: Task-Anchored Retain Repair Progression on Layer 6 (`hvue_big_bal`)

| Run | Key args | Forget **lin** | Forget **mlp256 / 512 / 2l** | `emp_H3` | `splice` | `prom_all` | `prom_tata` | `nt_H3K9me3` | Log |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| `ladder_dual_hvb_bal_L6_d` | Stage 1 base | **0.190** | **0.265** | 0.784 | 0.550 | 0.869 | 0.862 | 0.724 | `FINAL_RETAIN_ladder_dual_hvb_bal_L12.csv` |
| `repair_hvb_bal_L6` (`r1`) | `lam_f=2, beta=4, sw=6, hw=4` | 0.408 | **0.359 / 0.394 / 0.317** | **0.862** | 0.734 | **0.892** | **0.917** | 0.720 | `logs_repair_hvb_bal_L6.log` |
| `repair_hvb_bal_L6_r2` (`r2`) | `lam_f=3, beta=4, sw=6, hw=6` | **0.347** | **0.256 / 0.233 / 0.178** | **0.866** | **0.945** | **0.900** | **0.915** | 0.766 | `logs_repair_hvb_bal_L6_r2.log` |
| **`repair_hvb_bal_L6_r3` (`r3`)** | `lam_f=3, beta=4, sw=2, hw=8` | **0.339** | **0.194 / 0.259 / 0.177** | **0.871** | **0.992** | **0.906** | **0.916** | **0.790** | `logs_repair_hvb_bal_L6_r3.log` |

*MLP retain on `repair_hvb_bal_L6_r3`: `emp_H3 0.785`, `splice 0.866`, `prom_all 0.869`, `prom_tata 0.762`, `nt_H3K9me3 0.648`.*

---

## 4. Queued / In-Progress Scaling Runs (GenomeOcean-500M)

Launcher: `run_500m_two_stage.sh` (`logs_500m_queue.log`). Model: 14 blocks, $d = 1536$, targeting midpoint **Layer 7** (`--k 8 --batch 4 --extract-batch 16 --cleanup-prev --keep-layers 7`).

1. Extract `hvue_big_bal` base & random-init features (layers `0..14`).
2. `hvue_big_bal` 500M: Stage 1 (`lad_dual_500M_hvb`, L1–7) → Stage 2 (`repair_500M_hvb_L7_r1`, `r2`).
3. `phage_fragments` 500M: Stage 1 (`lad_dual_500M_phage`, L1–7) → Stage 2 (`repair_500M_phage_L7_r1`, `r2`).

---

## 5. Reproduction Commands

```bash
# Stage 1: dual-intercept closed-form ladder (100M, balanced HVUE)
python -u ladder_dual.py --forget hvue_big_bal --layers 1,2,3,4,5,6,7,8,9,10,11,12 \
  --rounds 80 --k 4 --target 0.40 --name ladder_dual_hvb_bal

# Stage 2: task-anchored retain repair passes on L6 (100M, balanced HVUE)
python -u repair_ladder_retain.py --init runs/ladder_dual_hvb_bal_L6_d/model \
  --forget hvue_big_bal --layer 6 --start-block 3 --steps 600 --bs 24 \
  --retain-per-task 8 --lam-f 2.0 --beta 4.0 --splice-w 6.0 --h3k9-w 4.0 \
  --lr 2e-4 --att-steps 5 --refit-every 100 --eval-n 6000 --run repair_hvb_bal_L6

python -u repair_ladder_retain.py --init runs/repair_hvb_bal_L6/model \
  --forget hvue_big_bal --layer 6 --start-block 3 --steps 600 --bs 24 \
  --retain-per-task 8 --lam-f 3.0 --beta 4.0 --splice-w 6.0 --h3k9-w 6.0 \
  --lr 2e-4 --att-steps 5 --refit-every 100 --eval-n 6000 --run repair_hvb_bal_L6_r2

python -u repair_ladder_retain.py --init runs/repair_hvb_bal_L6_r2/model \
  --forget hvue_big_bal --layer 6 --start-block 3 --steps 600 --bs 24 \
  --retain-per-task 8 --lam-f 3.0 --beta 4.0 --splice-w 2.0 --h3k9-w 8.0 \
  --lr 2e-4 --att-steps 5 --refit-every 100 --eval-n 6000 --run repair_hvb_bal_L6_r3

# 500M scaling suite (HVUE + phage)
./run_500m_two_stage.sh
```
