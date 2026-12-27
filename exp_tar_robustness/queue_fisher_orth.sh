#!/bin/bash
# 1-to-1 ablation of retain-projected Fisher/LDA TAR (--orth-retain) vs fisher_sign_L6_t5_r03.
# Exact same hyperparams (tar_steps=5, ridge=0.3, lam_retain=5.0, steps=500); ONLY adds --orth-retain!
set -euo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

mkdir -p "$EXP_DIR/results" "$EXP_DIR/runs"
LOG="$EXP_DIR/results/queue_fisher_orth.log"
RUN="fisher_sign_L6_t5_r03_orth"

echo "[queue-orth] $(date) Step 1: Training $RUN (--orth-retain, tar_steps=5, ridge=0.3, lam_retain=5.0)..." | tee -a "$LOG"
"$PY" -u "$EXP_DIR/tar_fisher_fullparam.py" \
  --model 100M --init runs/repair_hvb_bal_L6_r3/model --forget hvue_big_bal \
  --layer 6 --upstream-layers 1,2 --w-upstream 0.25 \
  --steps 500 --bs 16 --retain-per-task 6 --lr 1.5e-5 \
  --lam-fisher 3.0 --lam-lda 3.5 --lam-mlp 2.0 --lam-robust 5.0 --lam-retain 5.0 \
  --ridge 0.3 --orth-retain --noise-std 0.005 --tar-opt sign --tar-steps 5 --tar-lr 1e-5 --tar-data mix --tar-bs 4 \
  --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
  --run "$RUN" \
  >> "$LOG" 2>&1

CKPT="$EXP_DIR/runs/$RUN/model"
for arm in forget retain other; do
  echo "[queue-orth] $(date) BOTH GATES PASSED! Running relearn_lm_suite ($RUN) arm=$arm..." | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT" --tag "$RUN" \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[queue-orth] $(date) ALL DONE!" | tee -a "$LOG"
