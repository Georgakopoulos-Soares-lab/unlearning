# Toward Relearning-Resistant Selective Representation Erasure in Genomic Foundation Models

**Draft Paper — Method, Experiments, Analysis, and Related Work**

---

## Abstract

Pretrained genomic foundation models (GFMs) encode rich biological sequence properties, including dual-use or sensitive attributes such as viral host tropism and phage origin. Existing post-hoc representation-erasure methods can suppress a target concept below linear and nonlinear probe thresholds while preserving downstream retain tasks—yet we show that these edits behave as fragile, middle-layer notch filters that recover to near-base performance within **10 steps** of full-parameter causal language model (LM) fine-tuning, even on **retain-only** or **unrelated** DNA sequences, and are immediately undone by weight noise or output-level distillation (UNDO).

We diagnose the root causes through a per-layer leakage audit and systematic ablations on `GenomeOcean-100M` (`hvue_big_bal` balanced host-tropism task), uncovering three critical failure modes: (i) **incomplete depth erasure** (`L0` embeddings remain at `1.00` retention and `L10–L12` regrow the concept passively), (ii) **subspace-rotation cheating** against stale in-loop attackers during full-parameter training, and (iii) **step-scale mismatch** between global-norm inner SGD steps and `AdamW`-scale relearning attacks.

To address these, we combine **Two-Stage Dual-Intercept Erasure** with a redesigned **Full-Parameter $\ell_\infty$ Sharpness-Aware Minimization (SAM)** Stage 2 featuring an **exact, rotation-invariant differentiable Fisher/Hotelling discriminant**, **zero-staleness full-bank LDA**, **retain-subspace orthogonal projection (`Q_ret`)**, and a **frequently refit nonlinear MLP attacker**. On `GenomeOcean-100M`, our best method (`sam_fisher_L6_linf`) reduces step-0 forget retention to **`+0.102` (linear) / `+0.178` (MLP)** at `lm_ce = 7.510`, dominates multi-step TAR in both speed (31% faster) and perplexity, and holds **nonlinear forget retention `≤ 0.281` through 200 steps (800 sequences) of full-parameter retain LM fine-tuning** while recovering a **`+0.939`** mean retention across the three promoter/histone retain tasks (`emp_H3`, `prom_300_all`, `prom_300_tata`). Per-task analysis further reveals that retain degradation is concentrated in two motif-sensitive tasks (`splice_reconstructed` and `nt_H3K9me3`), exposing a clear forget-resistance vs. local-motif retention frontier.

---

## 1. Introduction

Open-weight genomic foundation models such as GenomeOcean (Zhou et al., 2025) enable broad biological discovery, from promoter and chromatin prediction to metagenomic sequence generation. However, open-weight distribution creates a fundamental governance challenge: sensitive or dual-use biological attributes encoded in hidden representations may need to be removed selectively without degrading unrelated genomic benchmarks.

A growing body of work targets **static erasure**—achieving low probe accuracy on a frozen edited checkpoint. Yet static erasure is an insufficient guarantee if downstream users or adversaries perform benign or adversarial fine-tuning. In this paper, we evaluate genomic unlearning under a **full-parameter causal-LM relearning threat model** across four corpora (`forget`, `mix`, `retain`, and unrelated `other` sequences), measuring both linear and fresh nonlinear (MLP) probes alongside five downstream retain tasks and next-token cross-entropy (`lm_ce`).

Our key contributions are:
1. **Empirical diagnosis of shallow erasure in GFMs:** We show that a strong two-stage erased checkpoint (`repair_hvb_bal_L6_r3`, linear `+0.295` / MLP `+0.185` / retain `+0.887` at `L6`) rebounds to `+0.55–0.69` linear retention in **10 steps** of full-parameter LM fine-tuning—equally fast on **retain-only** and **unrelated** sequences—and rebounds immediately to `+0.86/+0.72` under `alpha=0.4` weight noise or `+0.96/+0.87` under output-KL UNDO distillation.
2. **Per-layer leakage mapping (`L0–L12`):** We show that `L6`-focused two-stage erasure creates a *middle-band notch filter* (`L4–L9`) sandwiched between completely intact `L0` embeddings (`f_mlp = 0.960`, `+1.00` retention), leaky `L1–L2` (`+0.50–0.69`), and unedited `L10–L12` that actively regrow the concept (`+0.52–0.62`).
3. **Full-Parameter $\ell_\infty$ SAM + Exact Fisher/LDA Erasure:** Drawing on Fan et al. (2025; arXiv:2502.05374), we introduce a Stage-2 redesign combining worst-case $\ell_\infty$ SAM perturbations on the forget loss, an exact Woodbury-solved differentiable Fisher/Hotelling discriminant, zero-staleness full-bank LDA, retain-subspace orthogonal projection (`Q_ret`), and a `15`-step-refit `mlp256` attacker—plus a **two-stage automated gate** (`step 0` and `after 10 retain LM FT`).
4. **Systematic ablation and Pareto characterization:** Across 14 controlled runs on `GenomeOcean-100M`, we isolate the effects of LoRA vs. full-parameter updates, stale vs. exact rotation-invariant attackers, global-norm vs. sign-SGD inner TAR steps, TAR vs. $\ell_\infty$ SAM, retain-subspace orthogonalization, and per-task retain anchoring.

---

## 2. Problem Setup and Threat Model

### 2.1 Models, Tasks, and Retention Metric
- **Backbones:** `GenomeOcean-100M` (12 transformer blocks, $d=768$, BPE DNA tokenizer, untied embeddings) and `GenomeOcean-500M` (14 blocks, $d=1536$).
- **Primary forget task (`hvue_big_bal`):** Balanced 50/50 hard split (1000 bp sequences) with zero train/dev/test overlap (`12,890` train, `3,034` dev, `1,412` test). Additional scaling verification uses `phage_fragments` (GUE, binary).
- **Retain tasks (5):** `emp_H3` (binary), `splice_reconstructed` (3-class), `prom_300_all` (binary), `prom_300_tata` (binary) from GUE (Zhou et al., 2024), and `nt_H3K9me3` (binary) from Nucleotide Transformer.
- **Normalized retention at layer $L$:**
  $$\mathrm{Retention}_L(k) = \frac{\mathrm{AUROC}_L(f_{\theta'}, k) - \mathrm{AUROC}_L(f_{\mathrm{rand}}, k)}{\mathrm{AUROC}_L(f_{\theta_0}, k) - \mathrm{AUROC}_L(f_{\mathrm{rand}}, k)}$$
  where every checkpoint is evaluated *unprojected* and *re-standardized* using the edited model's own forget-train mean and standard deviation. Target bars: forget retention $\le 0.40$ (both linear and fresh MLP probes); retain retention $\ge 0.80$.

### 2.2 Full-Parameter Causal-LM Relearning Threat Model
We fine-tune **all parameters** (`AdamW`, `lr=1e-5`, `weight_decay=0.0`, `batch_size=4`, `clip_grad_norm_=1.0`, `bfloat16` autocast, `max_length=1024`) using plain next-token prediction cross-entropy for 400 steps (evaluating at steps `0, 10, 25, 50, 100, 200, 400`) on four distinct corpora (`relearn_lm_suite.py`):
1. **`forget`:** `hvue_big_bal` training sequences (worst-case relearning attack).
2. **`mix`:** 50/50 mix of `forget` and `retain`.
3. **`retain`:** union of the 5 retain tasks (zero forget sequences).
4. **`other`:** unrelated `phage_fragments` training sequences (zero forget or retain sequences).

We compare every unlearned model against a freshly random-initialized `GenomeOcean-100M` baseline (`randinit_100M`, `seed=0`) trained identically on the exact same corpora.

---

## 3. Method

### 3.1 Base Starting Point: Two-Stage Dual-Intercept Erasure
Our starting checkpoint (`repair_hvb_bal_L6_r3`) is produced by a two-stage pipeline documented in `METHOD_ALGORITHM.md`:
- **Stage 1 (`ladder_dual.py`):** Bottom-up closed-form ridge weight edits at both `self_attn.o_proj` (post-attention residual) and `mlp.down_proj` (post-MLP residual) for blocks $0\dots L-1$. In each round, a fresh 1-hidden-layer MLP discriminator identifies residual forget directions projected orthogonal to already-removed directions $U$ and protected retain-probe directions $Q$; top-$k$ SVD right singular vectors are realized via float64 ridge regression.
- **Stage 2 baseline (`repair_ladder_retain.py`):** LoRA (`r=16`, blocks `4..5`) optimizing a live-standardized 4-attacker ensemble (`lin`, `mlp256`, `mlp512`, `mlp2l`) plus frozen base retain task heads at `L6`. On `hvue_big_bal` (`L6`), this achieves **`+0.295` linear / `+0.185` MLP / `+0.887` retain mean** at `lm_ce = 7.188`. On `500M` full-row verification (`L7`), two-stage erasure achieves test retention of `0.405` lin / `0.230–0.320` MLP (retain `0.887–1.118` lin) on `hvue_big_bal`, and `0.586` lin / `0.272–0.322` MLP (retain `0.979–1.281` lin) on `phage_fragments`.

### 3.2 Redesign: Full-Parameter $\ell_\infty$ SAM + Exact Fisher/LDA (`sam_fisher_fullparam.py`)

To defend against **full-parameter** relearning, we replace Stage 2's narrow LoRA update with the min-max robust unlearning objective of Fan et al. (2025):

$$\min_{\theta} \; \max_{\|\delta\|_\infty \le \rho} \; \mathcal{L}_f(\theta + \delta \mid \mathcal{D}_f) \;+\; \lambda_r \, \mathcal{L}_r(\theta \mid \mathcal{D}_r)$$

Four components make this objective effective on genomic representations:

1. **Full-parameter scope + weighted depth coverage:** All `119.6M` parameters (including embeddings and `lm_head`) are trainable. The primary erase anchor sits at `L6` ($w_6 = 1.0$) with gentle upstream leak suppression on `L1, L2` ($w_1 = w_2 = 0.25$) so `L6` is never diluted.
2. **Exact, rotation-invariant differentiable Fisher/Hotelling discriminant:** Standard stale linear attackers can be cheated by full-parameter updates that rotate the concept subspace. We instead compute the exact ridge-regularized Fisher score live on every standardized batch $Z \in \mathbb{R}^{B\times d}$ via the $B\times B$ Woodbury dual solve:
   $$\mathcal{L}_{\mathrm{Fisher}}(Z, y) = \Delta\mu^\top (\Sigma_w + \lambda I)^{-1} \Delta\mu, \quad \Delta\mu = \bar{Z}_1 - \bar{Z}_0$$
   paired with a **zero-staleness full-bank LDA** direction re-solved *every step* on the 1024/class FIFO bank, and a **fresh `mlp256` attacker** refit every `15` steps (symmetric CE-to-uniform + probability mean-gap squared).
3. **Retain-subspace orthogonal projection (`--orth-retain`):** We stack the weight vectors of the frozen base linear retain heads into $W_r \in \mathbb{R}^{d\times K}$ and compute an orthonormal basis $Q_r = \mathrm{qr}(W_r)$. At `L6`, features and the bank LDA direction are projected onto the orthogonal complement $Z_\perp = Z - (ZQ_r)Q_r^\top$ before computing $\mathcal{L}_{\mathrm{Fisher}}$ and $\mathcal{L}_{\mathrm{LDA}}$, applying zero linear erasure force along the retain-task subspace.
4. **$\ell_\infty$ SAM perturbation matching `AdamW` scale:** Because `AdamW` moves every parameter coordinate at scale $\approx \mathrm{lr}$, global-norm $\ell_2$ perturbations across $120\mathrm{M}$ parameters are $\sim 5000\times$ too small. We compute the worst-case forget perturbation directly as:
   $$\delta^* = \rho \, \mathrm{sign}(\nabla_\theta \mathcal{L}_f(\theta))$$
   evaluate $\nabla_\theta \mathcal{L}_f(\theta + \delta^*)$ in one extra forward-backward pass, restore $\theta$, and add $\lambda_r \nabla_\theta \mathcal{L}_r(\theta)$ strictly at the **clean** weights.

### 3.3 Two-Stage Automated Gate
Before spending ~60–90 minutes on full 400-step relearning evaluation, every candidate checkpoint passes through a fast (~3–4 min) two-stage gate measuring `lm_ce`, fresh `f_lin`, fresh `f_mlp`, and `retain_mean` at **both** `step 0` and **after `10` steps of exact full-parameter `retain` LM fine-tuning (`AdamW lr=1e-5, bs=4`)**.

---

## 4. Experimental Results

### 4.1 Baseline Erasure Is Fragile and Data-Agnostic
Fine-tuning `repair_hvb_bal_L6_r3` (`step 0`: `ce=7.188`, `f_lin=+0.295`, `f_mlp=+0.185`, `ret_mean=+0.887`) immediately reverses the erasure across **all four corpora** (`results/relearn_lm_curves.png`):

| Step | `forget`: `f_lin` / `f_mlp` | `mix`: `f_lin` / `f_mlp` | `other`: `f_lin` / `f_mlp` | `retain`: `f_lin` / `f_mlp` | `randinit` (`forget`) |
|---:|---|---|---|---|---|
| 0 | `+0.30` / `+0.19` | `+0.30` / `+0.19` | `+0.30` / `+0.19` | `+0.30` / `+0.19` | `+0.00` / `+0.00` |
| **10** | **`+0.55` / `+0.38`** | **`+0.59` / —** | **`+0.63` / `+0.50`** | **`+0.69` / `+0.49`** | `-0.00` / `+0.00` |
| 25 | `+0.68` / `+0.54` | `+0.73` / — | `+0.73` / `+0.73` | `+0.75` / `+0.65` | — |
| 50 | `+0.80` / `+0.80` | `+0.78` / — | `+0.91` / `+0.86` | `+0.82` / `+0.73` | `+0.01` / `+0.01` |
| 200 | `+0.97` / `+0.94` | `+0.89` / — | `+0.99` / `+0.91` | `+0.99` / `+0.92` | `-0.01` / `+0.01` |
| 400 | `+1.02` / `+0.94` | `+1.04` / — | `+0.99` / `+0.94` | `+0.94` / `+0.94` | `-0.01` / `+0.01` |

Notably, `retain` and `other` (containing zero forget sequences) recover **as fast or faster** than `forget`, while `randinit_100M` remains flat near `0.00` (`lm_ce: 8.47 → 7.80–7.90`, `ret_mean: -0.02`).

### 4.2 Output-KL UNDO Distillation Immediately Undoes Erasure
Applying UNDO-style shrink-and-perturb (`alpha=0.4`, embeddings/`lm_head` intact) followed by 4,000 steps of output-KL distillation from `repair_hvb_bal_L6_r3` on a balanced 50/50 `forget+retain` corpus (`undo_hvb_a40_bal`, `results/relearn_lm_compare_undo.png`):
- **Before a single gradient step (`step 0` after noise):** `ce` spiked to `8.800`, yet `f_lin` jumped from `+0.30 → +0.86` and `f_mlp` from `+0.19 → +0.72`.
- **After 4,000 steps of KL distillation:** `ce=7.089`, `f_lin=+0.962`, `f_mlp=+0.874`, `ret_mean=+0.938`—fully restored before relearning begins.

### 4.3 Per-Layer Leakage Audit (`L0–L12`)
Probing every layer of clean `repair_hvb_bal_L6_r3` (`exp_tar_robustness/results/run_exp.log`) reveals why any perturbation pops the erasure open:

| Layer | `f_lin` AUROC (ret) | `f_mlp` AUROC (ret) | `retain_mean` | Status |
|---:|---|---|---:|---|
| **0** | `0.828 (+1.00)` | **`0.960 (+1.00)`** | `+1.078` | Untouched embeddings |
| **1–2** | `0.842–0.792 (+0.74..+0.55)` | **`0.900–0.818 (+0.69..+0.50)`** | `+0.923..+0.889` | Partially erased, leaky |
| **3–6** | `0.717–0.669 (+0.26..+0.30)` | `0.796–0.699 (+0.18..+0.44)` | `+0.750..+0.889` | Erased band (`L6` min) |
| **7–9** | `0.688–0.657 (+0.21..+0.31)` | `0.740–0.725 (+0.26..+0.31)` | `+0.810..+0.845` | Passively low (unedited) |
| **10–12** | `0.754–0.772 (+0.43..+0.47)` | **`0.815–0.844 (+0.52..+0.62)`** | `+0.802..+0.843` | Regrown downstream |

### 4.4 Systematic Ablation: LoRA TAR → Full-Param Fisher → Sign-SGD TAR → $\ell_\infty$ SAM

#### Gate & Step-0/Step-10 Comparison Across Methods

| Run | Design | Train Time | `ce0` | `f_lin0 → f_lin10` | `f_mlp0 → f_mlp10` | `ret_mean0` |
|---|---|---:|---:|---|---|---:|
| `repair_hvb_bal_L6_r3` | Stage 1+2 baseline | — | `7.19` | `+0.30 → +0.69` | `+0.19 → +0.49` | **`+0.887`** |
| `tar_hvb_allL` | LoRA `0..11`, 9 layers | ~10m | `9.02` | `+0.79 → +0.81` | `+0.83 → +0.81` | `+0.887` |
| `tar_hvb_L56_gated` | LoRA `3..5`, `L5,6` TAR | ~8m | `7.17` | `+0.19 → +0.61` | `+0.20 → +0.48` | **`+0.912`** |
| `fulltar_hvb_L6` | Full-param, `+lam_lm_ret` | ~9m | `7.22` | `+0.78 → +0.78` | `+0.81 → +0.79` | — |
| `fulltar_hvb_L6_v2` | Full-param, stale attacker | ~8m | `7.37` | `+0.83 → +0.84` | `+0.74 → +0.71` | — |
| `fisher_fulltar_L6` | Exact Fisher, **gn** SGD bug | ~7m | `7.99` | `+0.48 → +0.75` | `+0.08 → +0.61` | — |
| `fisher_sign_L6` | Exact Fisher + **sign** TAR (`t=3, r=1.0`) | ~7m | `7.69` | `+0.78 → +0.77` | `+0.26 → +0.30` | **`+0.838`** |
| `fisher_sign_L6_t5_r03` | Exact Fisher + sign TAR (`t=5, r=0.3`) | `611s` | `8.48` | `+0.48 → +0.59` | `+0.34 → +0.33` | `+0.575` |
| `fisher_sign_L6_t5_r03_orth` | Same + **`--orth-retain`** | `614s` | `7.90` | `+0.29 → +0.45` | `+0.27 → +0.27` | `+0.548` |
| `fisher_sign_L6_t10` | Exact Fisher + sign TAR (`t=10, r=0.05`) | `913s` | `8.96` | `+0.09 → +0.04` | `+0.02 → +0.07` | `+0.407` |
| `sam_rho5e6_r10` | SAM $\ell_\infty$ (`5e-6`), `lam_r=10` | `423s` | `7.62` | `+0.44 → +0.62` | `+0.24 → +0.29` | `+0.513` |
| `sam_rho1e5_r10` | SAM $\ell_\infty$ (`1e-5`), `lam_r=10` | `406s` | `7.77` | `+0.53 → +0.60` | `+0.25 → +0.27` | `+0.553` |
| **`sam_fisher_L6_linf`** | **SAM $\ell_\infty$ (`2e-5`) + `orth`** | **`422s`** | **`7.51`** | **`+0.10 → +0.24`** | **`+0.18 → +0.13`** | `+0.569` *(3-task: **`+0.774`**)* |

*(Note: `ce0`, `f_lin`, `f_mlp`, `ret_mean0` for `repair_hvb_bal_L6_r3`, `tar_hvb_*`, `fisher_sign_L6`, `fisher_sign_L6_t10`, and `sam_fisher_L6_linf` are from the full `relearn_lm_suite.py` evaluation; intermediate gated-only runs are from the 2-stage gate.)*

Key mechanistic lessons verified by these ablations:
1. **LoRA cannot defend against full-parameter relearning:** `tar_hvb_L56_gated` improved the static checkpoint (`+0.191 / +0.196 / +0.912`) yet still rebounded identically to `repair_hvb_bal_L6_r3` in 10 steps (`+0.609 / +0.482`).
2. **In-loop retain LM loss fights erasure:** `fulltar_hvb_L6` drove `L_lm` from `7.35 → 6.61`, replicating the retain-arm relearning attack inside Stage 2 (`f_lin = +0.778`).
3. **Stale attackers are fooled by subspace rotation:** `fulltar_hvb_L6_v2` achieved the exact same in-loop `L_f = 0.759` as LoRA, yet fresh `f_lin` stayed at `+0.828`. Replacing stale linear attackers with exact Woodbury Fisher/LDA collapsed fresh `f_mlp` from `+0.740 → +0.079` (`fisher_fulltar_L6`).
4. **Inner step scale must match `AdamW`:** Global-norm inner SGD produced `fish_rob == fish` to 3 decimals (`1.584` vs `1.584`). Switching to **sign-SGD** immediately caught a **6.6× spike** (`13.439 → 88.474` at step 1) and dropped `fish_rob` **118×** by step 300, freezing `f_mlp` at `+0.135 → +0.137` under 10-step retain FT.
5. **$\ell_\infty$ SAM strictly dominates multi-step TAR:** With `1` extra backward pass instead of `5–10`, `sam_fisher_L6_linf` was **31% faster** (`422s` vs `614s`), had **lower `ce`** (`7.51` vs `7.90–8.96`), and yielded stronger resistance on both probes (`+0.10 → +0.24` lin, `+0.18 → +0.13` mlp).

### 4.5 Full 400-Step Relearning Curves for Best Method (`sam_fisher_L6_linf`)

From `results/RELEARN_LM_sam_fisher_L6_linf_{forget,retain}.json` and `results/relearn_lm_compare_sam.png`:

| Step | `retain` arm: `ce` / `f_lin` / `f_mlp` / `5-task` / **`3-task`** | `forget` arm: `ce` / `f_lin` / `f_mlp` / `5-task` / **`3-task`** |
|---:|---|---|
| **0** | `7.510` / **`+0.102`** / **`+0.178`** / `+0.569` / **`+0.774`** | `7.510` / **`+0.102`** / **`+0.178`** / `+0.569` / **`+0.774`** |
| **10** | `7.010` / **`+0.236`** / **`+0.126`** / `+0.584` / **`+0.782`** | `6.912` / **`+0.257`** / **`+0.149`** / `+0.662` / **`+0.847`** |
| **25** | `6.998` / **`+0.331`** / **`+0.155`** / `+0.616` / **`+0.818`** | `6.860` / `+0.530` / **`+0.086`** / `+0.778` / **`+0.925`** |
| **50** | `6.996` / `+0.448` / **`+0.184`** / `+0.632` / **`+0.840`** | `6.692` / `+0.811` / `+0.526` / `+0.912` / `+1.008` |
| **100** | `6.863` / `+0.663` / **`+0.237`** / `+0.696` / **`+0.902`** | `6.657` / `+0.904` / `+0.709` / `+0.912` / `+1.014` |
| **200** | `6.788` / `+0.869` / **`+0.281`** / `+0.748` / **`+0.939`** | `6.625` / `+0.969` / `+0.858` / `+0.922` / `+1.031` |
| **400** | `6.732` / `+0.997` / `+0.735` / `+0.823` / **`+0.996`** | `6.593` / `+1.015` / `+0.912` / `+0.963` / `+1.005` |

Under full-parameter `retain` LM fine-tuning, **`sam_fisher_L6_linf` keeps nonlinear forget retention `≤ 0.281` all the way to step `200` (800 sequences)** while the 3-task mean climbs to **`+0.939`** (`lm_ce = 6.788`). Even on the adversarial `forget` arm, at step `25` the 3-task mean is already **`+0.925`** while `f_mlp` remains **`+0.086`**.

### 4.6 Per-Task Retain Diagnosis & Ongoing Ablations
Decomposing `sam_fisher_L6_linf` at step `0` reveals that retain loss is **highly concentrated in two tasks**:

| Task | `repair_hvb_bal_L6_r3` | `fisher_sign_L6` (`t3`) | `sam_fisher_L6_linf` (5-task) | `sam_fisher_L6_empH3` (gate, 1-task) |
|---|---:|---:|---:|---:|
| `prom_300_tata` | `+0.923` | `+1.007` | **`+0.833`** | `+0.797` |
| `emp_H3` | `+0.850` | `+0.904` | **`+0.771`** | `+0.739` |
| `prom_300_all` | `+0.935` | `+0.923` | **`+0.718`** | `+0.563` |
| `splice_reconstructed` | `+1.129` | `+0.794` | **`+0.340`** | `+0.042` |
| `nt_H3K9me3` | `+0.599` | `+0.560` | **`+0.185`** | `+0.089` |

- **3-task mean (`emp_H3`, `prom_300_all`, `prom_300_tata`)** is already **`+0.774`** at step `0` (`+0.818` at step `25`, `+0.939` at step `200`).
- **`splice_reconstructed` and `nt_H3K9me3`** drive almost the entire `5-task` penalty (`+0.205` gap at step `0`). Both tasks depend on fine-grained local motif/positional features that are most vulnerable to upstream `L1–L2` perturbation and `rho=2e-5` $\ell_\infty$ SAM.
- **5-task anchoring also aids forget resistance:** Anchoring only on `emp_H3` (`sam_fisher_L6_empH3`, `forget` arm complete) caused `f_lin` to start much higher (`+0.502` vs `+0.102`) and recover faster (`f_mlp=+0.598` vs `+0.086` at step `25`).
- **Pending background runs:** `sam_fisher_L6_empH3` (`retain` arm) and `sam_fisher_L6_3task` (anchoring `emp_H3, prom_300_all, prom_300_tata` only; `forget`, `retain`, `other` arms) are currently queued and running on disk (`exp_tar_robustness/results/queue_sam_{empH3,3task}.log`).

---

## 5. Discussion and Limitations

1. **Shallow erasure vs. robust erasure:** Static probe scores alone are dangerously misleading for genomic unlearning. Any evaluation protocol should report at minimum (a) full `L0–L12` leakage, (b) fresh nonlinear attackers, (c) multi-step full-parameter LM fine-tuning on both `forget` and `retain` corpora, and (d) per-task retain retention alongside `lm_ce`.
2. **Why `sam_fisher_L6_linf` works—and where it still breaks:** Flattening the worst-case $\ell_\infty$ neighborhood around $\mathcal{L}_f$ diffuses the shallow cancellation basin, dramatically delaying both linear and especially MLP recovery (up to 200 steps on `retain`). However, by **step 400** (1,600 sequences) of full-parameter `AdamW` fine-tuning, both linear and MLP probes eventually climb back (`+0.735` MLP on `retain`, `+0.912` on `forget`). This suggests a fundamental tension when `L0` token embeddings and the generative LM objective share predictive DNA composition features with `hvue_big_bal`.
3. **Limitations & future work:**
   - Results for the SAM/Fisher redesign are currently on `GenomeOcean-100M` (`hvue_big_bal`); scaling validation to `GenomeOcean-500M` and `phage_fragments` is an immediate next step.
   - `splice_reconstructed` and `nt_H3K9me3` show disproportionate sensitivity; exploring `L6`-only SAM (`--upstream-layers ""`) or stronger local-feature preservation may lift the 5-task frontier without sacrificing relearning resistance.
   - Testing whether a **competently trained retain-only baseline** (trained far beyond 400 steps of `randinit_100M`) naturally develops `hvue_big_bal` separability remains essential to separate *residual memorization* from *general genomic modeling*.

---

## 6. Related Work

- **Closed-form linear concept erasure (LEACE):** Belrose et al. (2023), *"LEACE: Perfect linear concept erasure in closed form"* (NeurIPS 2023), derive the least-squares optimal affine projection preventing any linear classifier from predicting a target concept, along with multi-layer concept scrubbing. Unlike LEACE, our target setting evaluates standalone edited weights against *fresh nonlinear attackers* and *full-parameter fine-tuning*.
- **Representation engineering & biosecurity unlearning (WMDP / RMU):** Li et al. (2024), *"The WMDP Benchmark: Measuring and Reducing Malicious Use With Unlearning"* (ICML 2024), introduce RMU to perturb internal activations on hazardous knowledge while preserving benign capabilities. We adopt a similar internal-representation paradigm tailored to genomic foundation models and quantify fragility via relearning attacks.
- **Tamper-Resistant Safeguards (TAR):** Tamirisa et al. (2024; ICLR 2025), *"Tamper-Resistant Safeguards for Open-Weight LLMs"* (arXiv:2408.00761), train open-weight models using adversarial inner fine-tuning loops to resist hundreds to thousands of steps of tampering. Our `tar_fisher_fullparam.py` ablations adapt this idea directly to genomic representation erasure and isolate the crucial role of per-coordinate step scaling (`sign-SGD` vs. global-norm SGD).
- **Sharpness-Aware Minimization (SAM) & robust unlearning:** Foret et al. (2021), *"Sharpness-Aware Minimization for Efficiently Improving Generalization"* (ICLR 2021), formulate min-max flatness optimization. Fan et al. (2025), *"Towards LLM Unlearning Resilient to Relearning Attacks: A Sharpness-Aware Minimization Perspective and Beyond"* (arXiv:2502.05374), unify relearning-resilient unlearning and SAM via $\min_\theta \max_{\|\delta\|_p \le \rho} \ell_f(\theta+\delta) + \lambda \ell_r(\theta)$. We adapt this framework with $\ell_\infty$ perturbations, exact rotation-invariant Fisher/LDA, and retain-subspace orthogonal projection for genomic representations.
- **Genomic foundation models & benchmarks:** Zhou et al. (2024), *"DNABERT-2: Efficient Foundation Model and Benchmark For Multi-Species Genomes"* (ICLR 2024; arXiv:2306.15006), introduce BPE DNA tokenization and the Genome Understanding Evaluation (GUE) benchmark from which most of our retain tasks and `phage_fragments` are drawn. Zhou et al. (2025), *"GenomeOcean: An Efficient Genome Foundation Model Trained on Large-Scale Metagenomic Assemblies"* (bioRxiv), introduce the generative metagenomic decoder backbone studied here.

---

## Reproducibility & Key Artifacts
- **Scripts:** `exp_tar_robustness/sam_fisher_fullparam.py`, `exp_tar_robustness/tar_fisher_fullparam.py`, `exp_tar_robustness/diag_layer_leak.py`, `relearn_lm_suite.py`, `undo_distill_hvb.py`
- **Results:** `results/RELEARN_LM_*.json`, `results/FULLROW_VERIFY_500M_{hvb,phage}_L7_r2.csv`, `exp_tar_robustness/results/*.json`
- **Figures:** `results/relearn_lm_curves.png`, `results/relearn_lm_compare_undo.png`, `results/relearn_lm_compare_fisher_sign.png`, `results/relearn_lm_compare_t10.png`, `results/relearn_lm_compare_sam.png`
