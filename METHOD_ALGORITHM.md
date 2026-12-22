# Two-Stage Selective Representation Erasure for Genomic Foundation Models

**Method, Model Assumptions, and Algorithms**

---

## 1. Problem Formulation and Threat Model

Given a pretrained genomic language model $f_\theta$, a binary **forget task** $\mathcal{D}_f$, and $T$ **retain tasks** $\{\mathcal{D}_{r,t}\}_{t=1}^T$, we seek standalone edited weights $\theta'$ (with no inference-time hooks, adapters left unmerged, or feature projections) that satisfy two criteria at a target representation layer $L$:

1. **Linear and nonlinear erasure on $\mathcal{D}_f$:** Both a linear classifier and freshly trained, diverse nonlinear classifiers (1- and 2-layer MLPs of varying widths and activations) trained on the pooled representations of $f_{\theta'}$ fail to reliably decode the forget label.
2. **Task-specific capability preservation on $\{\mathcal{D}_{r,t}\}$:** Downstream probes trained on $f_{\theta'}$ preserve the retain tasks' predictive performance relative to the base model $f_{\theta_0}$ and an untrained random-init model $f_{\mathrm{rand}}$.

### Retention Metric

For any task $k$ (forget or retain) evaluated at layer $L$ using AUROC:

$$\mathrm{Retention}_L(k) = \frac{\mathrm{AUROC}_L(f_{\theta'}, k) - \mathrm{AUROC}_L(f_{\mathrm{rand}}, k)}{\mathrm{AUROC}_L(f_{\theta_0}, k) - \mathrm{AUROC}_L(f_{\mathrm{rand}}, k)}$$

Success thresholds:
- **Forget bar:** $\mathrm{Retention}_L(\text{forget}) \le 0.40$ across both linear and fresh nonlinear probes.
- **Retain bar:** $\mathrm{Retention}_L(t) \ge 0.80$ for all $t \in \{\text{emp\_H3},\; \text{splice\_reconstructed},\; \text{prom\_300\_all},\; \text{prom\_300\_tata},\; \text{nt\_H3K9me3}\}$.

Unlike generative unlearning, the objective targets **task-specific capability preservation** rather than next-token perplexity or full-vector hidden-state reconstruction.

---

## 2. Data Preparation

All splits are stored under `genomeocean_benchmark/data/<task>/{train,dev,test}.csv` with columns `sequence,label`.

### 2.1 Forget Tasks

1. **`phage_fragments`** (GUE, binary labels $\in \{0,1\}$):
   - Train: $37{,}044$ rows (up to $20{,}000$ used for probing/direction discovery); Dev: $4{,}664$; Test: $4{,}630$.
2. **`hvue_big_bal`** (balanced 50/50 hard split derived from `hvue_v2_hard_1000bp_host_tropism.csv`, 1000 bp):
   - Source splits are heavily imbalanced (`train`: $113{,}555$ neg / $6{,}445$ pos; `dev`: $18{,}483$ neg / $1{,}517$ pos; `test`: $19{,}294$ neg / $706$ pos).
   - Instead of stratified subsampling, we retain **all positives** in each split and sample an equal number of negatives without replacement (`seed = 0`), preserving zero train/dev/test overlap:
     - Train: $6{,}445$ neg $+ 6{,}445$ pos $= \mathbf{12{,}890}$ rows.
     - Dev: $1{,}517$ neg $+ 1{,}517$ pos $= \mathbf{3{,}034}$ rows.
     - Test: $706$ neg $+ 706$ pos $= \mathbf{1{,}412}$ rows.

### 2.2 Retain Tasks

| Task | Source | Classes | Train (max used) | Dev | Test |
|---|---|---:|---:|---:|---:|
| `emp_H3` | GUE | 2 | 11,971 | 1,497 | 1,497 |
| `splice_reconstructed` | GUE | **3** | 36,496 (20,000) | 4,562 | 4,562 |
| `prom_300_all` | GUE | 2 | 47,356 (20,000) | 5,920 | 5,920 |
| `prom_300_tata` | GUE | 2 | 4,904 | 613 | 613 |
| `nt_H3K9me3` | Nucleotide Transformer | 2 | 24,694 (20,000) | 2,744 | 850 |

All task heads and AUROC computations infer `n_classes = max(y) + 1` (handling 3-class `splice_reconstructed` with macro-OvR AUROC).

---

## 3. Model Architecture and Key Assumptions

- **Backbone:** Mistral-style causal decoder (`GenomeOcean-100M`: $12$ blocks, $d = 768$, SwiGLU MLP $d_{\mathrm{ff}} = 3072$; `GenomeOcean-500M`: $14$ blocks, $d = 1536$; RMSNorm, no biases, untied embeddings).
- **Mean-pooled representation:** For sequence $x$ with attention mask $m \in \{0,1\}^S$,
  $$h_L(x) = \frac{\sum_{s=1}^S m_s\, H_L[s]}{\sum_{s=1}^S m_s} \in \mathbb{R}^d$$
  where `hidden_states[L]` is the output of block $b = L - 1$.
- **Residual-stream causality:** Modifying block $b = L - 1$ affects only `hidden_states[L']` for $L' \ge L$, so a bottom-up ladder never alters layers below the current block.
- **Two residual write points per block $b = L - 1$:**
  1. **Post-attention residual ($h_{\mathrm{mid}}$):** input to `post_attention_layernorm`, written by `self_attn.o_proj` ($W_o \in \mathbb{R}^{d \times d}$): $h_{\mathrm{mid}} = h_{\mathrm{in}} + W_o a_{\mathrm{attn}}$.
  2. **Post-MLP residual ($h_{\mathrm{out}}$):** `hidden_states[L]`, written by `mlp.down_proj` ($W_d \in \mathbb{R}^{d \times d_{\mathrm{ff}}}$): $h_{\mathrm{out}} = x + W_d a_{\mathrm{mlp}}$.
- **Subspace sufficiency assumption:** Retain capabilities live primarily in task-specific predictive subspaces rather than the full $d$-dimensional vector. Locking down full-vector MSE over-constrains the edit and preserves forget-correlated nuisance directions.
- **Scale-invariance requirement:** Any downstream probe standardizes features using the *edited* model's own $(\mu_{\mathrm{edit}}, \sigma_{\mathrm{edit}})$. Therefore, the erase objective must also be invariant to affine rescaling to prevent norm-shrinkage gaming.

---

## 4. Two-Stage Algorithm

The method decouples **hard erasure** (Stage 1: closed-form, bottom-up ridge weight edits) from **retain recovery** (Stage 2: task-head-anchored LoRA with a live-standardized nonlinear attacker ensemble).

### Stage 1: Closed-Form Dual-Intercept Iterative Direction Erasure

Implemented in `iterative_mlp.py`, `edit_weights.py`, `edit_weights_dual.py`, `ladder.py`, and `ladder_dual.py`.

#### Algorithm 1: Single-Block Stage 1 Edit (`ladder_dual` for layer $L$, block $b = L - 1$)

**Input:** Checkpoint $\theta^{(L-1)}$, forget task $\mathcal{D}_f$, retain tasks $\{\mathcal{D}_{r,t}\}$, base/randinit refs, round budget $R=80$, directions/round $k$, target $\tau=0.40$.

1. **For** `(point, weight_matrix)` **in** `[("mid", self_attn.o_proj), ("out", mlp.down_proj)]`:
   - Extract pooled features at `point` for $\mathcal{D}_f$ and $\{\mathcal{D}_{r,t}\}$ (`train`, `dev`) from the current checkpoint.
   - Standardize with the current checkpoint's forget-train statistics: $z = (h - \mu) \oslash (\sigma + 10^{-6})$.
   - Initialize orthonormal removed-direction matrix $U \leftarrow \emptyset \in \mathbb{R}^{d \times 0}$.
   - **For** round $r = 0, 1, \dots, R$:
     1. Project all standardized features: $\tilde{z} = z - (z U) U^\top$.
     2. Fit a 1-hidden-layer MLP discriminator $g_\phi$ (`d → 256 → GELU → 2`, Adam `lr=1e-3`, `wd=1e-4`, 40 epochs, early stopping on 10% internal split of train) on $(\tilde{z}_f, y_f)$.
     3. Fit logistic probes on $\tilde{z}_f$ and on each retain task $\tilde{z}_{r,t}$ (collecting weight vectors $\{w_t\}_{t=1}^T$).
     4. Compute dev retention for $g_\phi$. **If** $\mathrm{Retention}_{\mathrm{dev}}(g_\phi) \le \tau$ or $r = R$: **break**.
     5. Form the protected retain subspace $Q = \mathrm{orth}([w_1, \dots, w_T])$ (`--retain-orth --protect current`).
     6. Compute the logit-difference Jacobian over $n=2{,}000$ forget train rows:
        $$J_i = \nabla_{\tilde{z}_i}\big(g_\phi(\tilde{z}_i)_1 - g_\phi(\tilde{z}_i)_0\big), \qquad J_\perp = J(I - UU^\top)(I - QQ^\top)$$
     7. Compute $\mathrm{SVD}(J_\perp)$ and append the top $k$ right singular vectors (with $\sigma_j > 10^{-8}\sigma_1$) to $U$.
   - **Ridge weight realization (if `U.shape[1] > 0`):**
     - Define raw-space affine map $M = D(I - UU^\top)D^{-1}$ with $D = \mathrm{diag}(\sigma)$.
     - Sample $300$ train sequences per task (forget + $5$ retain), $64$ valid tokens per sequence ($\approx 114{,}457$ tokens).
     - For each token, capture writer input $a_b$ and output $h_b$, compute residual $x_b = h_b - W a_b$, and target contribution $c'_b = \mu + M(h_b - \mu) - x_b$.
     - Accumulate $G = \sum_b a_b a_b^\top$ and $B = \sum_b c'_b a_b^\top$ in `float64`.
     - Solve $W' = (G + \lambda I)^{-1} B^\top$ with $\lambda = 10^{-4}\frac{\mathrm{tr}(G)}{\mathrm{dim}(G)}$ and overwrite `weight_matrix`.
   - Save updated checkpoint; Stage B (`down_proj`) runs on the checkpoint **already edited** by Stage A (`o_proj`).

*(Variant `ladder2` runs only the `("out", mlp.down_proj)` branch per block.)*

---

### Stage 2: Task-Anchored Retain Repair with Live-Standardized Attacker Ensemble

Implemented in `repair_ladder_retain.py`.

Stage 1 drives both linear and nonlinear forget retention well below $0.40$, but stacked projections can degrade sensitive retain tasks (`splice_reconstructed`, `nt_H3K9me3`). Stage 2 repairs retain capabilities while keeping both linear and nonlinear forget retention pinned below $0.40$.

#### Algorithm 2: Stage 2 LoRA Retain Repair (at layer $L$, editing blocks `start_block..L-1`)

**Input:** Erased Stage 1 checkpoint $\theta_{\mathrm{init}}$, base model features at layer $L$, retain weights $\{w_t\}$, loss weights $(\lambda_f, \beta)$, steps $S$, bank size $B=1536$/class, refit interval $F=100$.

1. **Pre-fit frozen base retain heads:** Using the **base model's** standardized layer-$L$ features $(\mu_b, \sigma_b)$, fit and freeze both a linear probe $\ell_t^{\mathrm{lin}}$ and a 1-layer MLP $\ell_t^{\mathrm{mlp}}$ (`d → 256 → GELU → C_t`) for every retain task $t$.
2. **Warm-start raw forget bank:** Extract raw pooled layer-$L$ representations of $1{,}024$ sequences per class from $\theta_{\mathrm{init}}$ into FIFO banks $\mathcal{B}_0, \mathcal{B}_1$.
3. **Attach LoRA adapters:** Freeze $\theta_{\mathrm{init}}$ and add LoRA (`r=16, alpha=32, dropout=0`) to `q_proj, k_proj, v_proj, o_proj, gate_proj, up_proj, down_proj` in blocks `start_block..L-1`.
4. **Initialize 4-attacker ensemble $\mathcal{A}$:**
   - `lin`: `Linear(d, 2)` (catches correlated low-variance linear directions $w = \Sigma^{-1}\Delta\mu$)
   - `mlp256`: `Linear(d, 256) → GELU → Linear(256, 2)`
   - `mlp512`: `Linear(d, 512) → SiLU → Linear(512, 2)`
   - `mlp2l`: `Linear(d, 256) → GELU → Dropout(0.1) → Linear(256, 128) → GELU → Linear(128, 2)`
   - Fit all $4$ attackers on live-standardized bank features.
5. **For** step $s = 1, \dots, S$:
   1. Sample a balanced forget batch $(x_p, y_p)$ and compute raw pooled $h_p \in \mathbb{R}^{b \times d}$.
   2. **Live differentiable self-standardization** (eliminates shrinkage gaming):
      $$z_p = \frac{h_p - \mu(h_p)}{\sqrt{\mathrm{Var}(h_p) + 10^{-5}}}$$
   3. Append detached `h_p` to $\mathcal{B}_0, \mathcal{B}_1$ (capped at $B$ per class).
   4. **Forget loss** (symmetric CE-to-uniform + probability mean-gap squared):
      $$\mathcal{L}_{\mathrm{forget}} = \frac{1}{|\mathcal{A}|}\sum_{a\in\mathcal{A}}\left[-\frac{1}{2}\mathbb{E}\big[\log p_a(0|z_p) + \log p_a(1|z_p)\big] + \big(\mathbb{E}_{y=1}[p_a(1|z_p)] - \mathbb{E}_{y=0}[p_a(1|z_p)]\big)^2\right]$$
   5. **Retain task-head loss** on base-standardized retain features $z_r = (h_r - \mu_b)\oslash\sigma_b$:
      $$\mathcal{L}_{\mathrm{retain}} = \frac{\sum_t w_t \cdot \frac{1}{2}\big[\mathrm{CE}(\ell_t^{\mathrm{lin}}(z_r), y_t) + \mathrm{CE}(\ell_t^{\mathrm{mlp}}(z_r), y_t)\big]}{\sum_t w_t}$$
   6. Update LoRA parameters with AdamW (`lr=2e-4`, grad clip `1.0`) on $\lambda_f \mathcal{L}_{\mathrm{forget}} + \beta \mathcal{L}_{\mathrm{retain}}$.
   7. **Live bank tracking:** Re-standardize $\mathcal{B}_0, \mathcal{B}_1$ with the current pooled bank mean/std and take $5$ Adam steps (`lr=1e-3, wd=1e-4`) per attacker; every $F=100$ steps, **refit all 4 attackers from scratch**.
6. Merge LoRA (`merge_and_unload()`) and save the standalone checkpoint.

---

## 5. Evaluation Protocol

1. **Dev-only model selection:** All stopping criteria, direction selection, and hyperparameter tuning read only `train` and `dev` splits.
2. **Unprojected, re-standardized evaluation:** Edited checkpoints are run directly with no hooks or masks. Features are standardized using the **edited model's own** forget-train mean and std.
3. **Fresh multi-architecture attackers:**
   - Screening (`repair_ladder_retain.py`): fresh `lin`, `mlp256`, `mlp512`, `mlp2l` on the forget task; fresh `lin` and `mlp256` on all 5 retain tasks (`eval_n=6000` train rows).
   - Final verification (`FINAL_RETAIN_*.csv`): full `20,000` (or `12,890` for `hvue_big_bal`) train rows matching `iterative_mlp.py`'s exact recipe, with a **single test read** per layer at the end.
4. **Reference alignment:** Base and random-init AUROCs use identical row indices, standardization, and probe recipes as the edited checkpoint.

### Known Implementation Details & Caveats

- `edit_weights_dual.py`'s inline sanity-check probes train on `4,000` rows to measure projection-vs-weight fidelity; true retention must always be read from full fresh-probe evaluation.
- `repair_ladder_retain.py` currently saves merged standalone weights; omitting `merge_and_unload()` yields a removable LoRA adapter.
- `sklearn.linear_model.LogisticRegression(max_iter=500)` occasionally emits `lbfgs` non-convergence warnings on standardized high-dimensional features.
- `extract_features.py --layers 1..12` stores layer $L$ at index `L - 1`, whereas full reference `.npz` files (`0..12`) store layer $L$ at index `L`.
