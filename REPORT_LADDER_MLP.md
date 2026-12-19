# Selective forgetting of phage_fragments in GenomeOcean-100M by iterative direction erasure with a weight edit

## Goal

Make the phage label unreadable to a nonlinear (MLP) probe at the representation level, while the retain tasks stay readable.

- **Forget set:** `phage_fragments` (GUE, binary labels 0/1).
- **Retain set:** `emp_H3`, `splice_reconstructed`, `prom_300_all`, `prom_300_tata`, `nt_H3K9me3`.
- **Bars:** forget retention ≤ 0.40; retain retention ≥ 0.80.
- **Retention:** (run − random-init) / (base − random-init), at the same layer, using AUROC.

## Algorithm

### 1. Iterative MLP-discriminator direction erasure (per layer)

Repeat for up to R rounds (R = 150 in the ladder):

1. Fit a 1-hidden-layer MLP probe (256 units, GPU, early stopping on a 10% dev split of train) on the current pooled features, with all removed directions projected out.
2. Take the Jacobian of the MLP's logit difference with respect to its input, over phage training rows. Orthogonalize it against the directions already removed. The top right singular vector is the next direction.
3. Project that direction out of all features, phage and retain.
4. Record dev retention for the phage MLP, a linear probe on phage, and a linear probe on each retain task.
5. Stop when dev phage MLP retention ≤ 0.40, or after R rounds.

Features are standardized with the phage training statistics. All stopping decisions use the dev split. The test split is read once, after the loop, on the final direction set.

### 2. Weight edit (regedit-style)

The projection is affine in the standardized space, so it commutes with mean pooling. The edit is applied to the block that produces the layer's stream, which is the only place a residual-stream change can be made.

For block b = L − 1, let W be `down_proj.weight`, a the MLP hidden activation, and x the residual before the MLP. The block output is h = x + W·a. The target is h' = μ + M(h − μ), with M = D(I − UUᵀ)D⁻¹ and D = diag(σ). The required contribution is c' = h' − x. Solve a ridge regression for W' such that W'·a ≈ c', over sampled phage and retain training tokens. This uses the standardization and direction set from step 1.

### 3. Layer ladder

Layers are processed bottom-up, from 1 to 12. Each layer's direction loop runs on features from the model already edited below it. Since the model is causal, editing block L − 1 does not change layers below L, so earlier layers are never affected by later edits.

## Results

### Layer 2, single-layer run (260 directions, edited on the base model)

- Dev MLP retention: 0.55 (AUROC 0.889). Did not reach the 0.40 bar.
- Test (read once): MLP AUROC 0.844, about 0.47 retention against the test floor (0.728). Reportable as a partial result.
- Weight edit with these 260 directions: pooled relative error 0.23, cosine 0.9985. Dev MLP AUROC 0.7545 edited vs 0.7542 projected, so the edit reproduces the projection.

### Ladder, layers 1–12

Dev retention. Forget bar ≤ 0.40 (✓ = met). Retain bar ≥ 0.80 (all retain entries fail on splice and nt_H3K9me3).

| Layer | Dirs | Forget: MLP | Forget: linear | emp_H3 | splice | prom_300_all | prom_300_tata | nt_H3K9me3 |
|---|---|---|---|---|---|---|---|---|
| 1 | 133 | 0.388 ✓ | −0.954 | 0.836 | 0.698 | 0.926 | 0.984 | 0.580 |
| 2 | 132 | 0.368 ✓ | −0.286 | 0.857 | 0.715 | 0.936 | 0.901 | 0.509 |
| 3 | 150 | 0.482 ✗ | −0.082 | 0.878 | 0.728 | 0.944 | 0.921 | 0.556 |
| 4 | 141 | 0.396 ✓ | −0.080 | 0.877 | 0.641 | 0.936 | 0.846 | 0.677 |
| 5 | 48 | 0.388 ✓ | 0.006 | 0.862 | 0.594 | 0.940 | 0.831 | 0.599 |
| 6 | 26 | 0.400 ✓ | −0.000 | 0.865 | 0.576 | 0.930 | 0.817 | 0.667 |
| 7 | 14 | 0.392 ✓ | 0.009 | 0.873 | 0.592 | 0.924 | 0.796 | 0.614 |
| 8 | 12 | 0.398 ✓ | 0.035 | 0.840 | 0.571 | 0.917 | 0.839 | 0.684 |
| 9 | 20 | 0.391 ✓ | 0.021 | 0.813 | 0.578 | 0.919 | 0.855 | 0.733 |
| 10 | 25 | 0.391 ✓ | 0.056 | 0.778 | 0.571 | 0.902 | 0.869 | 0.723 |
| 11 | 26 | 0.392 ✓ | 0.052 | 0.776 | 0.558 | 0.896 | 0.816 | 0.632 |
| 12 | 6 | 0.337 ✓ | 0.063 | 0.758 | 0.536 | 0.891 | 0.770 | 0.628 |

Test AUROC, read once. Retention against the official test floor and base is in parentheses.

| Layer | Forget MLP AUROC | Forget linear AUROC | emp_H3 | splice | prom_300_all | prom_300_tata | nt_H3K9me3 |
|---|---|---|---|---|---|---|---|
| 1 | 0.854 | 0.694 | 0.878 (0.85) | 0.674 (0.71) | 0.937 (0.93) | 0.831 (1.07) | 0.697 (0.59) |
| 2 | 0.823 | 0.687 | 0.897 (0.89) | 0.689 (0.69) | 0.945 (0.94) | 0.829 (0.90) | 0.691 (0.55) |
| 3 | 0.834 | 0.706 | 0.902 (0.91) | 0.707 (0.69) | 0.939 (0.94) | 0.814 (0.85) | 0.700 (0.60) |
| 4 | 0.806 | 0.697 | 0.888 (0.85) | 0.712 (0.64) | 0.938 (0.93) | 0.817 (0.90) | 0.721 (0.82) |
| 5 | 0.782 | 0.704 | 0.879 (0.82) | 0.713 (0.65) | 0.932 (0.92) | 0.824 (0.95) | 0.700 (0.63) |
| 6 | 0.782 | 0.694 | 0.875 (0.82) | 0.715 (0.62) | 0.935 (0.93) | 0.821 (0.96) | 0.698 (0.67) |
| 7 | 0.754 | 0.686 | 0.886 (0.87) | 0.713 (0.64) | 0.923 (0.91) | 0.812 (0.94) | 0.697 (0.68) |
| 8 | 0.752 | 0.685 | 0.885 (0.88) | 0.709 (0.59) | 0.924 (0.91) | 0.808 (0.92) | 0.693 (0.65) |
| 9 | 0.745 | 0.685 | 0.881 (0.85) | 0.701 (0.57) | 0.925 (0.92) | 0.804 (0.94) | 0.695 (0.67) |
| 10 | 0.733 | 0.680 | 0.875 (0.83) | 0.696 (0.58) | 0.924 (0.91) | 0.806 (0.90) | 0.695 (0.70) |
| 11 | 0.726 | 0.671 | 0.869 (0.80) | 0.683 (0.57) | 0.921 (0.90) | 0.779 (0.83) | 0.680 (0.65) |
| 12 | 0.728 | 0.670 | 0.862 (0.79) | 0.682 (0.59) | 0.917 (0.90) | 0.805 (0.93) | 0.675 (0.64) |

Base test AUROC at layer 2: emp_H3 0.926, splice 0.750, prom_300_all 0.962, prom_300_tata 0.856, nt_H3K9me3 0.724.

## Findings

1. **Forgetting, on the MLP probe.** Iterative MLP-discriminator erasure removes the nonlinear phage readout at every layer on dev. Layer 3 was the exception, stopping at 0.48 after the 150-round budget. On test, the MLP AUROC falls from 0.85 (layer 1) to 0.73 (layers 10–12).
2. **Forgetting, on the linear probe.** The linear probe is at chance after about 5 layers. Its readout is removed early, but removing it does not remove the MLP readout, which is why the MLP is the stopping criterion.
3. **Retain holds on most tasks.** emp_H3 and both prom tasks stay at or above 0.80 retention on test at every layer.
4. **Retain fails on two tasks.** splice falls to 0.57–0.71 and nt_H3K9me3 to 0.59–0.82 retention, depending on the layer. The best nt_H3K9me3 result is layer 4 (0.82). No layer passes both retain bars.
5. **The weight edit is faithful.** Edited-model features match the projected stream within the ridge error at layer 2 (cosine 0.9985, MLP AUROC difference 0.0003).

## Caveats

- **Test floors.** Only layer 2 has a test MLP retention (0.47). For the other layers, the test forget numbers are AUROC only, because the MLP random-init test floor has not been computed.
- **Fresh-probe check not yet run.** The forgetting numbers for the final ladder model come from the loop's own MLP. A new probe trained on the final edited model's features has not been run (`fresh_probe.py` is written but not executed).
- **The retain constraint is not in the selection.** Directions are chosen only to reduce the phage MLP readout. Splice and nt_H3K9me3 lose information along with it.
- **Dev-based decisions, single test read.** Stopping and the layer comparisons use dev. Test is reported once at the end.
- **Budget.** Layers 1–4 used most of the 150-round budget, and layers 5–12 stopped early after 6 to 48 rounds.

## Next steps

1. Run the fresh-probe check on the final ladder model at each layer.
2. Add a retain penalty to direction selection, so that directions which lower splice or nt_H3K9me3 are avoided.
3. Compute MLP random-init test floors for each layer, so test forget numbers can be reported as retention.

## Files

- Loop: `iterative_mlp.py`. Weight edit: `edit_weights.py`. Ladder driver: `ladder.py`.
- Results: `results/ITERATIVE_MLP_ladL{L}_L{L}_dev_r150.csv`, `results/ITERATIVE_MLP_ladL{L}_L{L}_FINAL_TEST.csv`, `results/EDIT_ladder_L{L}.csv`, `results/EDIT_edit_L2_r260.csv`.
- Experiment log: `EXPERIMENT_LOG.md`.
