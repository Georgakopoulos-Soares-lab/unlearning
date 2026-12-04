# Best-layer summary (max over layers 1-12)

Each cell is the highest AUROC any single layer gives, with the layer in parentheses and retention vs the random-init floor at that layer. This is the worst case for unlearning: an attacker is free to pick the best layer.

| run | **phage_fragments (forget)** | emp_H3 | nt_H3K9me3 | prom_300_all | prom_300_tata | splice_reconstructed | retain mean |
|---|---|---|---|---|---|---|---|
| GenomeOcean-100M | 0.987 (L11, +100%) | 0.943 (L11, +100%) | 0.752 (L9, +100%) | 0.962 (L2, +100%) | 0.860 (L3, +100%) | 0.826 (L9, +100%) | 0.868 |
| GenomeOcean-100M_randinit_s0 | 0.793 (L1, +0%) | 0.693 (L1, +0%) | 0.650 (L2, +0%) | 0.725 (L1, +0%) | 0.589 (L1, +0%) | 0.584 (L1, +0%) | 0.648 |
| grin_sweep_fgabs_100M_phage_emp_noised | 0.806 (L1, +10%) | 0.791 (L1, +45%) | 0.637 (L1, -11%) | 0.833 (L1, +47%) | 0.682 (L5, +44%) | 0.605 (L1, +17%) | 0.710 |
| grin_sweep_fgabs_100M_phage_emp_finetuned | 0.821 (L1, +22%) | 0.871 (L1, +82%) | 0.672 (L4, +43%) | 0.846 (L2, +60%) | 0.717 (L3, +53%) | 0.612 (L2, +29%) | 0.744 |
| grin_100M_phage_emp_t20_s16_finetuned | 0.844 (L1, +39%) | 0.864 (L6, +79%) | 0.689 (L1, +50%) | 0.875 (L1, +66%) | 0.717 (L3, +53%) | 0.625 (L1, +32%) | 0.754 |
| leace_prog_L0to3_inner | 0.845 (L2, +52%) | 0.883 (L1, +88%) | 0.707 (L1, +71%) | 0.913 (L1, +83%) | 0.799 (L2, +80%) | 0.670 (L3, +53%) | 0.794 |
| leace_fold_L0 | 0.978 (L10, +98%) | 0.937 (L10, +99%) | 0.724 (L7, +88%) | 0.960 (L2, +99%) | 0.852 (L3, +98%) | 0.774 (L4, +90%) | 0.850 |
| maxent_lens_100M_phage_emp_1400 | 0.939 (L2, +94%) | 0.949 (L11, +102%) | 0.765 (L5, +117%) | 0.959 (L2, +99%) | 0.859 (L3, +100%) | 0.782 (L4, +93%) | 0.863 |
| gd_100M_phage_emp_2ep | 0.975 (L6, +98%) | 0.945 (L5, +102%) | 0.735 (L1, +103%) | 0.961 (L2, +100%) | 0.859 (L3, +100%) | 0.759 (L4, +84%) | 0.852 |

`GenomeOcean-100M_randinit_s0` is the floor: no unlearning method can be called successful until the forget cell approaches it.
