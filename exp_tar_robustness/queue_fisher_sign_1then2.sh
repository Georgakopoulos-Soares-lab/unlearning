#!/bin/bash
# Queued:
#   Job 1: Full 400-step relearning suite (forget & retain) on already-saved fisher_sign_L6
#   Job 2: Tighter Fisher/LDA + sign-SGD TAR (steps=600, ridge=0.2, lam_lda=4, lam_fisher=4)
#          with two-stage gate (<= 0.40); if both pass, run relearn_lm_suite (forget, retain, other)
set -euo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

mkdir -p "$EXP_DIR/results" "$EXP_DIR/runs"
LOG="$EXP_DIR/results/queue_1then2.log"

# --- Job 1: evaluate fisher_sign_L6 over 400 steps ---
CKPT1="$EXP_DIR/runs/fisher_sign_L6/model"
for arm in forget retain; do
  echo "[queue-1then2] $(date) Job 1 (fisher_sign_L6) arm=$arm..." | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT1" --tag fisher_sign_L6 \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

# --- Job 2: tighter fisher_sign_L6_tight ---
RUN2="fisher_sign_L6_tight"
echo "[queue-1then2] $(date) Job 2: Training $RUN2 (steps=600, ridge=0.2, lam_lda=4.0, lam_fisher=4.0)..." | tee -a "$LOG"
"$PY" -u "$EXP_DIR/tar_fisher_fullparam.py" \
  --model 100M --init runs/repair_hvb_bal_L6_r3/model --forget hvue_big_bal \
  --layer 6 --upstream-layers 1,2 --w-upstream 0.25 \
  --steps 600 --bs 16 --retain-per-task 6 --lr 1.5e-5 \
  --lam-fisher 4.0 --lam-lda 4.0 --lam-mlp 2.0 --lam-robust 5.0 --lam-retain 2.5 \
  --ridge 0.2 --noise-std 0.005 --tar-opt sign --tar-steps 3 --tar-lr 1e-5 --tar-data mix --tar-bs 4 \
  --refit-every 15 --gate --gate-max 0.40 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
  --run "$RUN2" \
  >> "$LOG" 2>&1

CKPT2="$EXP_DIR/runs/$RUN2/model"
for arm in forget retain other; do
  echo "[queue-1then2] $(date) Job 2 GATES PASSED! Running relearn_lm_suite ($RUN2) arm=$arm..." | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT2" --tag "$RUN2" \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[queue-1then2] $(date) ALL DONE!" | tee -a "$LOG"
