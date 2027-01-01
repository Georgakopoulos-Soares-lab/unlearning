#!/bin/bash
# Prioritized queue testing 1-stage SAM + full-bank L_LDA directly from pretrained GenomeOcean-100M:
#   - NO Stage 1 (--init base)
#   - NO upstream L1/L2 (--upstream-layers "")
#   - WITH L_LDA (--lam-lda 3.5) + L_Fisher (3.0) + refit L_MLP (2.5) + Q_r (--orth-retain) + 5-task L_r (5.0)
# Phases:
#   Phase 1 (~25 min): Train + 2-stage gate for onestage_lda_100M_{hvb,phage}_L6
#   Phase 2 (~4 hrs):  400-step all-layer relearning (forget & retain) for both 1-stage+LDA models
#   Phase 3 (~20 hrs): Full 16-arm all-layer relearning sweep (2-stage sam_fisher + randinit_preemb, 100M -> 500M)
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/queue_1stage_lda_then_allL.log"

# Phase 1: Train + gate BOTH 1-stage + LDA models
for spec in \
  "onestage_lda_100M_hvb_L6:hvue_big_bal" \
  "onestage_lda_100M_phage_L6:phage_fragments"; do
  IFS=':' read -r RUN FORGET <<< "$spec"
  echo "[1stage-lda] $(date) === Phase 1: Training $RUN (1-stage from base + L_LDA, no L1/L2) ===" | tee -a "$LOG"
  "$PY" -u "$EXP_DIR/sam_fisher_fullparam.py" \
    --model 100M --init base --forget "$FORGET" \
    --layer 6 --upstream-layers "" --orth-retain \
    --sam-norm linf --sam-rho 2e-5 \
    --steps 500 --bs 16 --retain-per-task 6 --lr 1.5e-5 \
    --lam-fisher 3.0 --lam-lda 3.5 --lam-mlp 2.5 --lam-retain 5.0 --ridge 0.3 \
    --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
    --run "$RUN" \
    >> "$LOG" 2>&1 || true
done

# Phase 2: All-layer relearning (forget & retain) for BOTH 1-stage + LDA models
for spec in \
  "onestage_lda_100M_hvb_L6:hvue_big_bal:phage_fragments:sam_fisher_L6_linf" \
  "onestage_lda_100M_phage_L6:phage_fragments:hvue_big_bal:sam_100M_phage_L6"; do
  IFS=':' read -r RUN FORGET OTHER REFS_TAG <<< "$spec"
  CKPT="$EXP_DIR/runs/$RUN/model"
  REFS="$EXP_DIR/results/diag_layers_${REFS_TAG}.json"
  for arm in forget retain; do
    echo "[1stage-lda] $(date) === Phase 2: $RUN/$arm (all-layer relearning) ===" | tee -a "$LOG"
    "$PY" -u "$EXP_DIR/relearn_all_layers.py" \
      --model 100M --checkpoint "$CKPT" --tag "$RUN" \
      --forget "$FORGET" --other "$OTHER" --arm "$arm" \
      --target-layer 6 --refs-json "$REFS" \
      --schedule 0,10,25,50,100,200,400 --lr 1e-5 \
      --batch-size 4 --extract-bs 32 --seed 0 \
      >> "$LOG" 2>&1 || true
  done
done

# Phase 3: Full 16-arm all-layer relearning sweep (2-stage sam_fisher + randinit_preemb, 100M -> 500M)
for spec in \
  "100M:sam_fisher_L6_linf:sam_fisher_L6_linf/model:hvue_big_bal:phage_fragments:6:sam_fisher_L6_linf:4:32" \
  "100M:randinit_100M_preemb_hvb:randinit_100M_preemb/model:hvue_big_bal:phage_fragments:6:sam_fisher_L6_linf:4:32" \
  "100M:sam_100M_phage_L6:sam_100M_phage_L6/model:phage_fragments:hvue_big_bal:6:sam_100M_phage_L6:4:32" \
  "100M:randinit_100M_preemb_phage:randinit_100M_preemb/model:phage_fragments:hvue_big_bal:6:sam_100M_phage_L6:4:32" \
  "500M:sam_500M_hvb_L7:sam_500M_hvb_L7/model:hvue_big_bal:phage_fragments:7:sam_500M_hvb_L7:2:8" \
  "500M:randinit_500M_preemb_hvb:randinit_500M_preemb/model:hvue_big_bal:phage_fragments:7:sam_500M_hvb_L7:2:8" \
  "500M:sam_500M_phage_L7:sam_500M_phage_L7/model:phage_fragments:hvue_big_bal:7:sam_500M_phage_L7:2:8" \
  "500M:randinit_500M_preemb_phage:randinit_500M_preemb/model:phage_fragments:hvue_big_bal:7:sam_500M_phage_L7:2:8"; do
  IFS=':' read -r MODEL TAG CKPT_REL FORGET OTHER TL REFS_TAG BS EBS <<< "$spec"
  CKPT="$EXP_DIR/runs/$CKPT_REL"
  REFS="$EXP_DIR/results/diag_layers_${REFS_TAG}.json"
  for arm in forget retain; do
    echo "[1stage-lda] $(date) === Phase 3: $TAG/$arm ($MODEL, $FORGET, target=L$TL) ===" | tee -a "$LOG"
    "$PY" -u "$EXP_DIR/relearn_all_layers.py" \
      --model "$MODEL" --checkpoint "$CKPT" --tag "$TAG" \
      --forget "$FORGET" --other "$OTHER" --arm "$arm" \
      --target-layer "$TL" --refs-json "$REFS" \
      --schedule 0,10,25,50,100,200,400 --lr 1e-5 \
      --batch-size "$BS" --extract-bs "$EBS" --seed 0 \
      >> "$LOG" 2>&1 || true
  done
done

echo "[1stage-lda] $(date) ALL DONE!" | tee -a "$LOG"
