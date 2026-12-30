# TODO — All-Layer Verification & Final Paper Consolidation

## Active Background Jobs
- [~] Finish `queue_diag_all_layers.sh` (`PID 2508107`, `PPID=1`)
  - [x] `sam_fisher_L6_linf` (`100M hvue_big_bal`, `L0–L12`) — `diag_layers_sam_fisher_L6_linf.json`
  - [~] `sam_100M_phage_L6` (`100M phage_fragments`, `L0–L12`) — in `after_10_steps_retain_LM_FT`
  - [ ] `sam_500M_hvb_L7` (`500M hvue_big_bal`, `L0–L14`)
  - [ ] `sam_500M_phage_L7` (`500M phage_fragments`, `L0–L14`)
- [ ] Finish `run_randinit_500m_phage_preemb.sh` (`PID 2508463`, `PPID=1`, queued behind `PID 2508107`)
  - [ ] `randinit_500M_preemb_phage` (`forget` arm, `L7`, chunked `ce_seqs` fix)
  - [ ] `randinit_500M_preemb_phage` (`retain` arm, `L7`, chunked `ce_seqs` fix)

## Post-Audit Consolidation & Reporting
- [ ] **Consolidate all-layer audit results** across all 4 `sam_fisher` models (`L0–L12` on `100M`, `L0–L14` on `500M`) vs. baseline `repair_hvb_bal_L6_r3` (clean & after 10 steps of retain LM FT).
- [ ] **Identify worst-case (highest forget retention) layer** for each model/task (excluding raw input embedding `L0`, and also report `L0` separately for transparency) for both `f_lin` and `f_mlp`.
- [ ] **Compute worst-layer relearning curves vs. `randinit_preemb`:** At **each** relearning step $t \in \{0, 10, 25, 50, 100, 200, 400\}$, take the **maximum forget retention across all post-embedding layers $L \ge 1$** ($\mathrm{Ret}_{\max}(t) = \max_{L \ge 1} \mathrm{Ret}_L(\text{forget}, t)$) — tracking how the highest forget retention anywhere in the network increases with training steps, for both `f_lin` and `f_mlp`, compared directly against `randinit_preemb`.
- [ ] **Report the worst-layer relearning curve $\mathrm{Ret}_{\max}(t)$** as the primary conservative unlearning metric (instead of only the single target layer `L6`/`L7`).
- [ ] **Update figures** (`paper/make_paper_figs.py`) at 1:1 `\textwidth` scale with thick lines, large markers, and body-matched 10pt fonts:
  - Per-layer heatmap / depth-profile figure comparing baseline vs. `sam_fisher` (`L0–L12` / `L0–L14`, clean & after 10 FT steps).
  - Updated `2×2` main relearning figure with completed `randinit_500M_preemb_phage` curves and worst-case layer overlay/panel.
- [ ] **Update `paper/main.tex` & rebuild `paper/main.pdf`** with the all-layer audit, worst-case reporting, and complete `2×2` `randinit_preemb` baseline.
- [ ] **Commit and push** all new JSONs, figures, `TODO.md`, and updated paper PDF to `origin/genomeocean-bench`.
