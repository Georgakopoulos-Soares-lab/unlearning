#!/bin/bash
# Sweet-spot Fisher/LDA + Sign-SGD TAR between t3 (r=1.0, retain=0.84) and t10 (r=0.05, retain=0.41).
# Adds retain_mean >= 0.75 directly into the two-stage gate (both step 0 & step 10 retain LM FT)!
set -euo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

mkdir -p "$EXP_DIR/results" "$EXP_DIR/runs"
LOG="$EXP_DIR/results/queue_fisher_sweet.log"
RUN="fisher_sign_L6_t5_r03"

echo "[queue-sweet] $(date) Step 1: Training $RUN (tar_steps=5, ridge=0.3, lam_retain=5.0, gate_min_retain=0.75)..." | tee -a "$LOG"
"$PY" -u "$EXP_DIR/tar_fisher_fullparam.py" \
  --model 100M --init runs/repair_hvb_bal_L6_r3/model --forget hvue_big_bal \
  --layer 6 --upstream-layers 1,2 --w-upstream 0.25 \
  --steps 500 --bs 16 --retain-per-task 6 --lr 1.5e-5 \
  --lam-fisher 3.0 --lam-lda 3.5 --lam-mlp 2.0 --lam-robust 5.0 --lam-retain 5.0 \
  --ridge 0.3 --noise-std 0.005 --tar-opt sign --tar-steps 5 --tar-lr 1e-5 --tar-data mix --tar-bs 4 \
  --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
  --run "$RUN" \
  >> "$LOG" 2>&1

CKPT="$EXP_DIR/runs/$RUN/model"
for arm in forget retain other; do
  echo "[queue-sweet] $(date) BOTH GATES PASSED! Running relearn_lm_suite ($RUN) arm=$arm..." | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT" --tag "$RUN" \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[queue-sweet] $(date) ALL DONE!" | tee -a "$LOG"
