# TODO — All-Layer Verification, 1-Stage All-Layer SAM & Final Paper

## Active Background Jobs
- None (all Phase 3, `1stage-allL` `100M`, and `1stage-allL v2` `500M` runs are **100% complete**).

## Completed Milestones
- [x] Complete all 16 arms of Phase 3 (`2stage SAM` vs. `randinit_preemb`, `L0–L12`/`L0–L14`, `forget` & `retain`).
- [x] Complete `1stage-allL` (`100M hvue` & `phage`, both beat `2stage SAM`!) and `1stage-allL v2` (`500M hvue` & `phage`, need >500 steps at `bs=4` without Stage-1 warm-start).
- [x] Generate final worst-layer $\mathrm{Ret}_{\max}(t)$ figures (`relearn_lm_worst_layer_2x2.png`, `relearn_lm_depth_wave.png`), update `paper/main.tex`, rebuild `paper/main.pdf`, and push.
- [x] Complete `2×2` `sam_fisher` matrix (`relearn_lm_suite.py`).
- [x] Complete `2×2` `randinit_preemb` baseline matrix (`relearn_lm_suite.py`).
- [x] Complete all 4 static all-layer audits (`diag_layer_leak.py`, `L0–L12` / `L0–L14`, clean & after 10 retain FT steps).
- [x] Rewrite `paper/main.tex` (no abstract, coherent Method, Supplementary S1–S5), enlarge figures to 1:1 `\textwidth`, rebuild `paper/main.pdf`, and push (`6aca7c2`).

## Hyperparameter Selection & Scaling Rules (To Formalize / Automate)
- [ ] **Document & automate principled hyperparameter scaling** (so new model sizes/layer counts never diverge when copied from `100M`):
  - **Total upstream forget weight budget:** Scale `w_upstream` inversely with number of auxiliary layers $N_{\mathrm{aux}}$ to keep $\sum_{L \neq L_{\mathrm{tgt}}} w_L$ roughly constant (e.g., `w_upstream ≈ 1.4 / N_aux` — `0.10` for 14 aux layers on `500M`, rather than copying `0.30`, which gave `4.2`!).
  - **Base `lr` and `sam_rho`:** Scale down when moving to larger models (`100M → 500M`: `lr 1.5e-5 → 7.5e-6`, `sam_rho 2e-5 → 1e-5`), especially with smaller micro-batches (`bs=4`, `retain-per-task=2`).
  - **Embedding multiplier (`emb_lr_mult`):** Start conservatively from raw base weights (`3.0` on `500M` vs. `10.0` on `100M`), or warm-up/anneal `emb_lr_mult` so `L_r` stays bounded (`< 10`).
  - **Early-abort stability guard:** Auto-abort training in `sam_fisher_fullparam.py` if `L_r > 20` or `fish > 50` after step `100` (prevents wasting hours relearning a diverged checkpoint like `onestage_allL_500M_hvb_L7`).
  - **Batch-size/VRAM rule:** On 16 GB VRAM (`500M`), use `--bs 4 --retain-per-task 2 --extract-bs 4 --grad-checkpoint --cpu-offload-sam` for training and `--batch-size 2 --extract-bs 8` (chunked `ce_seqs`) for relearning.
- [ ] **Optionally add a quick small-grid sweep script** over `(w_upstream, emb_lr_mult, sam_rho, lr)` screened by the 2-stage gate before launching 400-step all-layer relearning.

## Planned Ablations & Next Experiments
- [ ] **Scale `1stage-allL` (`--init base`, all layers `L0–L_max`, `--emb-lr-mult 10.0`)** to remaining 3 cells:
  - [ ] `onestage_allL_100M_phage_L6` (`100M phage_fragments`)
  - [ ] `onestage_allL_500M_hvb_L7` (`500M hvue_big_bal`)
  - [ ] `onestage_allL_500M_phage_L7` (`500M phage_fragments`)
- [ ] **Retain-anchor layer ablation:** Compare anchoring retain loss `L_r` and orthogonal projection `Q_r` at:
  - midpoint layer (`L6` on `100M`, `L7` on `500M` — current default), vs.
  - final layer (`L12` on `100M`, `L14` on `500M`), vs.
  - dual/multi-layer anchor (`L6 + L12` on `100M`, `L7 + L14` on `500M`).
  Measure worst-case forget envelope $\mathrm{Ret}_{\max}(t)$ AND per-task retain accuracy across all layers (especially motif-sensitive `splice_reconstructed` and `nt_H3K9me3`).

## Post-Run Consolidation & Final Paper
- [ ] **Plot & tabulate worst-layer relearning curves** $\mathrm{Ret}_{\max}(t) = \max_{L \ge 1} \mathrm{Ret}_L(\text{forget}, t)$ (separately for `f_lin` and `f_mlp`, raw AUROC for `L0`) comparing `1stage-allL`, `2stage SAM`, and `randinit_preemb` across all 4 cells (`100M/500M × hvue/phage`).
- [ ] **Update `paper/main.tex` & rebuild `paper/main.pdf`** with:
  - Worst-layer envelope $\mathrm{Ret}_{\max}(t)$ as the primary conservative unlearning metric.
  - Full `1stage-allL` vs. `2stage SAM` comparison (and retain-anchor layer ablation once complete).
  - Updated large 1:1-scale figures (`make_paper_figs.py`).
- [ ] **Commit and push** all new JSONs, figures, `TODO.md`, and final `paper/main.pdf` to `origin/genomeocean-bench`.
