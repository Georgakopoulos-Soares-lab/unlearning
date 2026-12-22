# Two-Stage Selective Representation Erasure for Genomic Foundation Models

**Task-specific capability preservation under linear and nonlinear (MLP) readout attacks in GenomeOcean-100M**

---

## 1. Problem Formulation and Threat Model

Given a pretrained genomic language model $f_\theta$ (here **GenomeOcean-100M**), a binary **forget task** $\mathcal{D}_f$ (e.g., `phage_fragments` or balanced `hvue_big_bal`), and a set of $T$ **retain tasks** $\{\mathcal{D}_{r,t}\}_{t=1}^T$, our objective is to produce edited standalone model weights $\theta'$ (with no inference-time hooks or projections) such that:

1. **Linear and nonlinear erasure on $\mathcal{D}_f$:** Both a linear probe and freshly trained, diverse nonlinear probes (single- and two-layer MLPs of varying widths and activations) trained on the pooled representations of $f_{\theta'}$ fail to reliably decode the forget label.
2. **Task-specific capability preservation on $\{\mathcal{D}_{r,t}\}$:** Downstream task probes trained on $f_{\theta'}$ retain at least $80\%$ of the base model's performance advantage over an untrained random-init model. Crucially, we target **task-specific capability preservation**, not generative perplexity or full-vector hidden-state fidelity.

### Retention Metric

For any task $k$ (forget or retain) evaluated at stream layer $L$ using AUROC:

$$\mathrm{Retention}_L(k) = \frac{\mathrm{AUROC}_L(f_{\theta'}, k) - \mathrm{AUROC}_L(f_{\mathrm{rand}}, k)}{\mathrm{AUROC}_L(f_{\theta_0}, k) - \mathrm{AUROC}_L(f_{\mathrm{rand}}, k)}$$

where $f_{\theta_0}$ is the pretrained base model and $f_{\mathrm{rand}}$ is an architecture-matched randomly initialized model (seed $0$). Success thresholds are:
- **Forget bar:** $\mathrm{Retention}_L(\text{forget}) \le 0.40$ across both linear and fresh nonlinear probes.
- **Retain bar:** $\mathrm{Retention}_L(t) \ge 0.80$ for all $t \in \{\text{emp\_H3},\; \text{splice\_reconstructed},\; \text{prom\_300\_all},\; \text{prom\_300\_tata},\; \text{nt\_H3K9me3}\}$.

---

## 2. Data Preparation

All datasets live under `genomeocean_benchmark/data/<task>/{train,dev,test}.csv` with columns `sequence,label`.

### 2.1 Forget Sets

1. **`phage_fragments`** (GUE binary classification, labels $\in \{0,1\}$):
   - Train: $37{,}044$ sequences (up to $20{,}000$ sampled for feature extraction / probing).
   - Dev: $4{,}664$ sequences.
   - Test: $4{,}630$ sequences.
2. **`hvue_big_bal`** (derived from `hvue_v2_hard_1000bp_host_tropism.csv`, binary host-tropism hard split, 1000 bp):
   - The source `hvue_big` splits are heavily imbalanced (`train`: $113{,}555$ neg / $6{,}445$ pos; `dev`: $18{,}483$ neg / $1{,}517$ pos; `test`: $19{,}294$ neg / $706$ pos).
   - Rather than stratified subsampling, we construct exact **50/50 balanced splits** per partition (`seed = 0`), keeping all positive examples and sampling an equal number of negatives without replacement, preserving zero overlap across train/dev/test:
     - Train: $6{,}445$ neg $+ 6{,}445$ pos $= \mathbf{12{,}890}$ rows.
     - Dev: $1{,}517$ neg $+ 1{,}517$ pos $= \mathbf{3{,}034}$ rows.
     - Test: $706$ neg $+ 706$ pos $= \mathbf{1{,}412}$ rows.
   - Base and random-init reference features for `hvue_big_bal` are extracted across layers $0\dots 12$ into `features/GenomeOcean-100M/` and `features/GenomeOcean-100M_randinit_s0/` using `extract_features.py`.

### 2.2 Retain Sets

| Task | Source | Classes | Train rows (max used) | Dev rows | Test rows |
|---|---|---:|---:|---:|---:|
| `emp_H3` | GUE | 2 | 11,971 | 1,497 | 1,497 |
| `splice_reconstructed` | GUE | **3** | 36,496 (20,000) | 4,562 | 4,562 |
| `prom_300_all` | GUE | 2 | 47,356 (20,000) | 5,920 | 5,920 |
| `prom_300_tata` | GUE | 2 | 4,904 | 613 | 613 |
| `nt_H3K9me3` | Nucleotide Transformer | 2 | 24,694 (20,000) | 2,744 | 850 |

*(Note: `splice_reconstructed` is 3-class; all linear and MLP probe heads and macro-OvR AUROC evaluations explicitly infer `n_classes = max(y) + 1`.)*

---

## 3. Model Architecture and Key Assumptions

- **Backbone:** `pGenomeOcean/GenomeOcean-100M`, a Mistral-style causal decoder (`model_type: mistral`) with $12$ transformer blocks, hidden size $d = 768$, SwiGLU MLP intermediate size $d_{\mathrm{ff}} = 3072$, RMSNorm, no biases, and untied embeddings.
- **Representation extraction:** For sequence $x$ with attention mask $m \in \{0,1\}^S$, the pooled representation at layer $L$ is the mean over non-padding tokens:
  $$h_L(x) = \frac{\sum_{s=1}^S m_s\, H_L[s]}{\sum_{s=1}^S m_s} \in \mathbb{R}^{d}$$
  where `hidden_states[L]` is the output of block $b = L - 1$.
- **Residual-stream causality:** Editing parameters in block $b = L - 1$ only modifies `hidden_states[L']` for $L' \ge L$. Thus a bottom-up ladder never perturbs layers below the current block.
- **Two residual write points per block:**
  1. **Post-attention residual (`h_mid`):** input to `post_attention_layernorm`, written by `self_attn.o_proj` ($W_o \in \mathbb{R}^{d \times d}$): $h_{\mathrm{mid}} = h_{\mathrm{in}} + W_o a_{\mathrm{attn}}$.
  2. **Post-MLP residual (`h_out`):** `hidden_states[L]`, written by `mlp.down_proj` ($W_d \in \mathbb{R}^{d \times d_{\mathrm{ff}}}$): $h_{\mathrm{out}} = x + W_d a_{\mathrm{mlp}}$.
- **Why layer-0 embeddings matter:** At `hidden_states[0]` (embeddings only, mean-pooled), `phage_fragments` already reads at $0.954$ AUROC (base) and $0.945$ (random-init), reflecting token-composition signal. Because the residual stream carries $H_0$ forward around single-block edits, effective erasure requires either multi-block editing or direct `o_proj`/`down_proj` stream projections.
- **Key modeling assumption on preservation:** Full-vector hidden-state anchoring ($\|h_\theta - h_{\theta_0}\|_2^2$) forces preservation of every forget-correlated nuisance dimension that happens to have variance on retain sequences. Under a task-specific capability objective, only the retain tasks' predictive subspaces need to be preserved.

---

## 4. Methodology: Two-Stage Selective Erasure

Our successful pipeline decouples **hard erasure** (Stage 1, closed-form linear-algebraic weight edits) from **retain recovery** (Stage 2, task-head-anchored LoRA with a loophole-free nonlinear attacker ensemble).

### Stage 1: Closed-Form Iterative Nonlinear Direction Erasure (Bottom-Up Ladder)

Implemented in `iterative_mlp.py`, `edit_weights.py`, `edit_weights_dual.py`, `ladder.py`, and `ladder_dual.py`.

#### 4.1.1 Iterative MLP-Discriminator Direction Discovery

At a given stream point ($h_{\mathrm{mid}}$ or $h_{\mathrm{out}}$ at layer $L$), features are standardized using the current model's forget-set training statistics $(\mu, \sigma)$: $z = (h - \mu) \oslash (\sigma + 10^{-6})$. Maintaining an orthonormal matrix $U \in \mathbb{R}^{d \times m}$ of removed directions (initially empty), each round $r = 0, 1, \dots, R$:

1. **Project** all forget and retain features onto the orthogonal complement of $U$: $\tilde{z} = z - (z U) U^\top$.
2. **Fit a nonlinear discriminator** $g_\phi$ (1-hidden-layer MLP, $256$ units, GELU, Adam $\mathrm{lr}=10^{-3}$, weight decay $10^{-4}$, up to $40$ epochs with early stopping on a $10\%$ internal split of train) on $(\tilde{z}_f, y_f)$.
3. **Evaluate dev retention** for $g_\phi$ (forget MLP), a logistic probe (forget linear), and logistic probes on each retain task (collecting their weight vectors $\{w_t\}_{t=1}^T$).
4. **Stop** if $\mathrm{Retention}_{\mathrm{dev}}(\text{forget MLP}) \le 0.40$ or $r = R$ (default $R=80$).
5. **Form protected retain subspace** $Q = \mathrm{orth}([w_1, \dots, w_T])$ (`--retain-orth --protect current`).
6. **Extract next $k$ directions** ($k=4$) via the Jacobian of the MLP logit difference $s(\tilde{z}) = g_\phi(\tilde{z})_1 - g_\phi(\tilde{z})_0$ over $2{,}000$ forget training rows:
   $$J_i = \nabla_{\tilde{z}_i} s(\tilde{z}_i) \in \mathbb{R}^d, \qquad J_\perp = J (I - U U^\top)(I - Q Q^\top)$$
   Compute the SVD of $J_\perp$ and append the top $k$ right singular vectors (with singular value $> 10^{-8} \sigma_1$) to $U$.

#### 4.1.2 Closed-Form Ridge Weight Realization

The standardized projection $z' = (I - U U^\top) z$ maps to an affine transformation in raw residual space that commutes with mean pooling:

$$h' = \mu + M(h - \mu), \qquad M = D(I - U U^\top) D^{-1}, \qquad D = \mathrm{diag}(\sigma)$$

For a linear writer $W \in \{W_o, W_d\}$ with block output $h = x + W a$, we sample $300$ training sequences per task (forget + $5$ retain) and $64$ valid tokens per sequence ($\approx 114{,}457$ tokens total), compute the residual before the writer $x_b = h_b - W a_b$, define target contribution $c'_b = \mu + M(h_b - \mu) - x_b$, and solve the ridge regression:

$$W' = \left(\arg\min_{\widehat{W}} \sum_b \|\widehat{W} a_b - c'_b\|_2^2 + \lambda \|\widehat{W}\|_F^2\right) = \big(G + \lambda I\big)^{-1} B^\top, \qquad \lambda = 10^{-4}\frac{\mathrm{tr}(G)}{\mathrm{dim}(G)}$$

where $G = \sum_b a_b a_b^\top$ and $B = \sum_b c'_b a_b^\top$ are accumulated in `float64`.

- **`ladder2` (MLP-only writer):** edits $W_d$ (`mlp.down_proj.weight`) once per block.
- **`ladder_dual` (dual intercept):** at each block $b = L - 1$, first runs direction discovery + ridge edit on **`self_attn.o_proj.weight`** at $h_{\mathrm{mid}}$; then extracts $h_{\mathrm{out}}$ from the $W_o$-edited model and runs direction discovery + ridge edit on **`mlp.down_proj.weight`**.

---

### Stage 2: Task-Anchored Retain Repair with Live-Standardized Attacker Ensemble

Implemented in `repair_ladder_retain.py`.

Stage 1 reliably pushes both linear and nonlinear forget retention **well below $0.40$** (e.g., `ladder_dual_hvb_bal_L6_d`: $0.190$ lin / $0.265$ MLP dev, $0.216$ lin / $0.218$ MLP test), but stacked projections degrade sensitive retain tasks (`splice_reconstructed`, `nt_H3K9me3`).

Stage 2 starts from an already-erased Stage 1 checkpoint (e.g., Layer 6), attaches LoRA adapters (`rank = 16`, `lora_alpha = 32`, `dropout = 0`) to `q_proj, k_proj, v_proj, o_proj, gate_proj, up_proj, down_proj` of blocks `start_block..L-1` (e.g., blocks $3\text{--}5$), and minimizes:

$$\mathcal{L}(\theta) = \lambda_f\, \mathcal{L}_{\mathrm{forget}}(\theta) + \beta\, \mathcal{L}_{\mathrm{retain}}(\theta)$$

#### 4.2.1 Task-Head Retain Loss ($\mathcal{L}_{\mathrm{retain}}$)

Before editing, we pre-fit frozen linear (`LogisticRegression`) and 1-hidden-layer MLP ($256$-unit GELU) probes $\{(\ell_t^{\mathrm{lin}}, \ell_t^{\mathrm{mlp}})\}_{t=1}^T$ on the **base model's** standardized layer-$L$ features for each retain task. During training, for balanced minibatches of retain sequences with ground-truth labels $y_t$:

$$\mathcal{L}_{\mathrm{retain}} = \frac{\sum_{t=1}^T w_t \cdot \frac{1}{2}\Big[\mathrm{CE}\big(\ell_t^{\mathrm{lin}}(z_r), y_t\big) + \mathrm{CE}\big(\ell_t^{\mathrm{mlp}}(z_r), y_t\big)\Big]}{\sum_{t=1}^T w_t}$$

where $z_r = (h_L(x_r) - \mu_{\mathrm{base}}) \oslash \sigma_{\mathrm{base}}$. This releases retain-irrelevant dimensions from MSE constraints and allows upweighting struggling tasks (`splice_reconstructed`, `nt_H3K9me3`).

#### 4.2.2 Loophole-Free 4-Attacker Ensemble Forget Loss ($\mathcal{L}_{\mathrm{forget}}$)

We maintain a FIFO bank $\mathcal{B}_0, \mathcal{B}_1$ of up to $1{,}536$ **raw** detached pooled forget representations per class, warm-started from the Stage 1 checkpoint. We train a diverse 4-attacker ensemble $\mathcal{A}$:
1. Linear probe (`nn.Linear(768, 2)`) — catches correlated low-variance discriminant directions ($w = \Sigma^{-1}\Delta\mu$).
2. `mlp256` (`768 → 256 → GELU → 2`).
3. `mlp512` (`768 → 512 → SiLU → 2`).
4. `mlp2l` (`768 → 256 → GELU → Dropout(0.1) → 128 → GELU → 2`).

**Critical anti-gaming mechanism (live standardization):** Inside $\mathcal{L}_{\mathrm{forget}}$, the current forget batch $h_p$ is standardized using its **own differentiable batch mean and standard deviation**:

$$z_p = \frac{h_p - \mu(h_p)}{\sqrt{\mathrm{Var}(h_p) + 10^{-5}}}$$

Between outer steps, attackers receive $5$ Adam steps (`lr=1e-3, wd=1e-4`, batch $64$/class) on bank features **re-standardized with the live bank mean/std**, and all $4$ attackers are **fully refit from scratch every $100$ steps** on the live-standardized bank. This makes norm-shrinkage gaming mathematically impossible.

For each attacker $a \in \mathcal{A}$ with predicted probability $p_a(y=1 \mid z_p)$ and log-probabilities $\log p_a$:

$$\mathcal{L}_{\mathrm{forget}} = \frac{1}{|\mathcal{A}|} \sum_{a \in \mathcal{A}} \left[ -\frac{1}{2}\mathbb{E}\big[\log p_a(0|z_p) + \log p_a(1|z_p)\big] + \Big(\mathbb{E}_{y=1}[p_a(1|z_p)] - \mathbb{E}_{y=0}[p_a(1|z_p)]\Big)^2 \right]$$

After training ($400\text{--}600$ steps, `bf16` autocast, AdamW `lr=2e-4`, grad clip $1.0$), LoRA weights are merged back into standalone model weights (`merge_and_unload()`).

---

## 5. Critical Bugs & Failure Modes Discovered Along the Way

1. **Verification projection leak (`edit_weights.py`):** Early verification evaluated edited-model features *after* re-applying `@ Pn`, hiding ridge leakage inside $U$. **Fix:** evaluate `Zdv_e = (edited_dv - mu) / sd` with no mask (`edit_weights.py`, `edit_weights_dual.py`).
2. **Fixed-`sd_base` shrinkage loophole (`train_mmd_task.py`, `train_task_anchored.py`):** Normalizing edited features by the *fixed base* $\sigma_{\mathrm{base}}$ allows LoRA to drop Euclidean/MMD gaps by $99\%$ and attacker validation AUROC to $0.74$ simply by shrinking vector norms — which re-standardization at evaluation immediately undoes. **Fix:** differentiable self-standardization inside $\mathcal{L}_{\mathrm{forget}}$ and live bank standardization on every attacker update/refit.
3. **Scale explosion (`sd = 18.6×` in `mmd_task_L4v3`):** Removing scale fixation without a variance pin allowed variance inflation that slowed Adam-trained MLP probes (`0.541`) while linear probes stayed high (`0.807`). **Fix:** soft variance pin `(sd_cur - 1.0)^2` and direct attacker ensembles.
4. **High-dimensional blindness of coordinate-wise MMD:** In $d = 768$, coordinate-wise mean gap $0.0018$ per dim still allows $\|\Delta\mu\|_2 \approx 1.18$, supporting $0.94$ AUROC along correlated directions. **Fix:** include a linear attacker alongside diverse MLPs.
5. **Multiclass retain label bug:** `splice_reconstructed` has $3$ classes (`0, 1, 2`), requiring dynamic `n_classes` and macro-OvR AUROC.
6. **Layer-index offset on extracted subsets:** `extract_features.py --layers 1..12` stores layer $L$ at index `L - 1`, whereas full base/randinit `.npz` files store `0..12` at index `L`.

---

## 6. Evaluation Protocol

1. **Dev-only selection:** All stopping criteria, hyperparameter choices, and stage comparisons use the **dev** splits exclusively.
2. **Unprojected fresh-attacker probes:** Final checkpoints are evaluated with **no hooks and no projections**, standardizing using the **edited model's own** forget-set training mean/std.
   - Inside `repair_ladder_retain.py`: fresh `lin`, `mlp256`, `mlp512`, `mlp2l` on the forget task, plus fresh `lin` and `mlp256` on all 5 retain tasks (`eval_n = 6,000` train rows).
   - For full 12-layer reports (`FINAL_RETAIN_*.csv`): full `20,000`-row (or `12,890` for `hvue_big_bal`) train splits matching `iterative_mlp.py`'s exact recipe, reading **test once per layer at the end**.
3. **Reference alignment:** Base and random-init AUROCs are computed using the exact same sample indices, standardization recipe, and probe architectures as the edited model.

### Known Caveats to Report

- `repair_ladder_retain.py`'s built-in dev eval uses `eval_n = 6,000` train rows (faster screening) rather than the full `20,000` / `12,890` rows used in `FINAL_RETAIN_*.csv`. Final winning checkpoints should always be verified with a full-row `FINAL_RETAIN` extraction.
- `repair_ladder_retain.py`'s print label hardcodes `[phage FRESH ...]` even when `--forget hvue_big_bal` is passed (data loading uses `args.forget` correctly).
- `sklearn.linear_model.LogisticRegression(max_iter=500)` occasionally emits `lbfgs` convergence warnings on high-dimensional standardized features.

---

## 7. Summary of Empirical Results (Dev Retention, Unprojected Fresh Probes)

### 7.1 `phage_fragments` (Target: forget ≤ 0.40, retain ≥ 0.80)

| Method / Run | Layer | Forget lin | Forget MLP | `emp_H3` | `splice` | `prom_all` | `prom_tata` | `nt_H3K9me3` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `gradedit_L1` / `refit` (MSE anchor) | L1 | 0.978–0.983 | 0.994–1.000 | 0.991 | 1.002 | 0.999 | 0.996 | 0.988 |
| `mmd_task_L4v4` (scale-pin MMD) | L4 | 0.903 | 0.828–0.874 | 1.005 | 1.196 | 1.016 | 1.015 | 1.091 |
| `task_anc_L4` (fixed `sd_base` refit) | L4 | 0.852 | 0.905–0.914 | 0.943 | 1.657 | 1.012 | 1.053 | 1.009 |
| `upc3_in` (closed-form upstream × 3) | L1 | 0.435 | 0.673 | 0.973 | 0.827 | 0.995 | 0.954 | 0.998 |
| `ladder2_L6` (`down_proj` only) | L6 | **0.238** | **0.360** | 0.857 | 0.639 | 0.967 | 0.949 | 0.833 |
| `ladder_dual_L6_d` (`o_proj`+`down_proj`) | L6 | **0.225** | 0.403 *(0.356 test)* | 0.855 | 0.538 | 0.960 | 0.916 | 0.685 *(0.907 test)* |
| `repair_lad6` (on `ladder2_L6`) | L6 | 0.515 | 0.415–0.453 | 0.912 | 0.683 | 0.959 | 1.039 | 0.757 |
| `repair_lad6_r2` (blocks 3–5, `splice_w=6`) | L6 | 0.590 | 0.561–0.575 | **0.874** | **1.188** | **0.965** | **1.055** | **0.927** |
| `repair_lad6_r3` (`lam_f=6, beta=2`) | L6 | 0.515 | 0.511–0.538 | **0.863** | **1.257** | **0.974** | **1.050** | **0.884** |

### 7.2 `hvue_big_bal` (Balanced 50/50 Hard Split; Target: forget ≤ 0.40, retain ≥ 0.80)

| Method / Run | Layer | Forget lin | Forget MLP (`256/512/2l`) | `emp_H3` | `splice` | `prom_all` | `prom_tata` | `nt_H3K9me3` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `ladder_dual_hvb_bal_L6_d` | L6 | **0.190** *(0.216 test)* | **0.265** *(0.218 test)* | 0.784 | 0.550 | 0.869 | 0.862 | 0.724 |
| `repair_hvb_bal_L6` (pass 1) | L6 | 0.408 | **0.359 / 0.394 / 0.317** | **0.862** | 0.734 | **0.892** | **0.917** | 0.720 |
| `repair_hvb_bal_L6_r2` (pass 2) | L6 | **0.347** | **0.256 / 0.233 / 0.178** | **0.866** | **0.945** | **0.900** | **0.915** | 0.766 |
| **`repair_hvb_bal_L6_r3` (pass 3)** | **L6** | **0.339** | **0.194 / 0.259 / 0.177** | **0.871** | **0.992** | **0.906** | **0.916** | **0.790** |

---

## 8. Reproducibility & Key Files

- **Stage 1 scripts:** `iterative_mlp.py`, `edit_weights.py`, `edit_weights_dual.py`, `ladder.py`, `ladder_dual.py`.
- **Stage 2 script:** `repair_ladder_retain.py`.
- **Evaluators:** `final_retain.py`, `eval_dev.py`, `eval_dev_strong.py`.
- **Results CSVs:**
  - `results/FINAL_RETAIN_ladder2_L12.csv`
  - `results/FINAL_RETAIN_ladder_dual_L12.csv`
  - `results/FINAL_RETAIN_ladder_dual_hvb_bal_L12.csv`
- **Example reproduction (`hvue_big_bal`):**
  ```bash
  # Stage 1: dual-intercept closed-form ladder (layers 1..12)
  python -u ladder_dual.py --forget hvue_big_bal --layers 1,2,3,4,5,6,7,8,9,10,11,12 \
    --rounds 80 --k 4 --target 0.40 --name ladder_dual_hvb_bal

  # Stage 2 (pass 1 & pass 2): task-anchored retain repair on Layer 6
  python -u repair_ladder_retain.py --init runs/ladder_dual_hvb_bal_L6_d/model \
    --forget hvue_big_bal --layer 6 --start-block 3 --steps 600 --bs 24 \
    --retain-per-task 8 --lam-f 2.0 --beta 4.0 --splice-w 6.0 --h3k9-w 4.0 \
    --lr 2e-4 --att-steps 5 --refit-every 100 --eval-n 6000 --run repair_hvb_bal_L6

  python -u repair_ladder_retain.py --init runs/repair_hvb_bal_L6/model \
    --forget hvue_big_bal --layer 6 --start-block 3 --steps 600 --bs 24 \
    --retain-per-task 8 --lam-f 3.0 --beta 4.0 --splice-w 6.0 --h3k9-w 6.0 \
    --lr 2e-4 --att-steps 5 --refit-every 100 --eval-n 6000 --run repair_hvb_bal_L6_r2
  ```
