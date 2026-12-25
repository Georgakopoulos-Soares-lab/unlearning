# Experiment: Per-Layer Leak Diagnostic & TAR-Style Erasure

Self-contained experiment testing **why** `repair_hvb_bal_L6_r3` rebounds under 10 steps of causal-LM fine-tuning and weight noise, and whether **TAR-style inner-step + flat-basin (noise) erasure** across multiple layers makes the unlearning resistant to relearning.

## Files
- `diag_layer_leak.py` — Extracts L0–L12 pooled features on `repair_hvb_bal_L6_r3` **before** and **after** 10 steps of retain-only causal-LM fine-tuning (`lr=1e-5, bs=4`), measuring `hvue_big_bal` linear/MLP AUROC & retention and mean retain linear retention at every layer. Writes `results/diag_layers.json`.
- `tar_repair_hvb.py` — Stage-2 LoRA repair on top of `repair_hvb_bal_L6_r3` (blocks `0..5`, erasing across layers `4,5,6`) combining:
  - Live-standardized 4-attacker ensemble (`lin`, `mlp256`, `mlp512`, `mlp2l`)
  - Frozen base retain task heads at L6
  - **Flat-basin noise (`--noise-std 0.02`)**: applies relative Gaussian noise to LoRA weights before computing the forget loss
  - **First-order TAR inner LM step (`--tar-steps 2 --tar-lr 5e-5 --tar-data mix`)**: takes inner causal-LM SGD steps, evaluates the forget loss on the post-step weights, and accumulates the gradient back to the pre-step weights
- `run_exp.sh` — Runs Phase 1 (diagnostic), Phase 2 (`tar_hvb_L6`), and Phase 3 (`relearn_lm_suite.py` `forget` & `retain` arms).

## Outputs
- `results/diag_layers.json`
- `results/tar_tar_hvb_L6.json`
- `runs/tar_hvb_L6/model`
- `../results/RELEARN_LM_tar_hvb_L6_forget.json`
- `../results/RELEARN_LM_tar_hvb_L6_retain.json`

## Run
```bash
bash exp_tar_robustness/run_exp.sh
```
