#!/bin/bash
# Exact Fisher/LDA + Sign-SGD TAR (matches AdamW per-coord step scale!) + two-stage gate.
# Only launches relearn_lm_suite (forget, retain, other) if BOTH step0 and step10 gates pass <= 0.40!
set -euo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

mkdir -p "$EXP_DIR/results" "$EXP_DIR/runs"
LOG="$EXP_DIR/results/queue_fisher_sign.log"
RUN="fisher_sign_L6"

echo "[queue-fisher-sign] $(date) Step 1: Fisher/LDA + sign-SGD TAR ($RUN)..." | tee -a "$LOG"
"$PY" -u "$EXP_DIR/tar_fisher_fullparam.py" \
  --model 100M --init runs/repair_hvb_bal_L6_r3/model --forget hvue_big_bal \
  --layer 6 --upstream-layers 1,2 --w-upstream 0.25 \
  --steps 300 --bs 16 --retain-per-task 6 --lr 1.5e-5 \
  --lam-fisher 2.5 --lam-lda 2.0 --lam-mlp 2.0 --lam-robust 4.0 --lam-retain 2.5 \
  --ridge 1.0 --noise-std 0.005 --tar-opt sign --tar-steps 3 --tar-lr 1e-5 --tar-data mix --tar-bs 4 \
  --refit-every 15 --gate --gate-max 0.40 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
  --run "$RUN" \
  >> "$LOG" 2>&1

CKPT="$EXP_DIR/runs/$RUN/model"
for arm in forget retain other; do
  echo "[queue-fisher-sign] $(date) BOTH GATES PASSED! Running relearn_lm_suite arm=$arm..." | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT" --tag "$RUN" \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[queue-fisher-sign] $(date) ALL DONE!" | tee -a "$LOG"
