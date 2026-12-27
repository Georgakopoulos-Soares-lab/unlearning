#!/bin/bash
# Queued pipeline for full-parameter TAR + flat-basin + logit-suppression redesign:
#   Step 1: tar_fullparam_hvb.py (with TWO-STAGE gate: step 0 & after 10 steps retain LM FT)
#   Step 2: ONLY if both gates pass <= 0.40, run relearn_lm_suite.py (forget, retain, other arms)
set -euo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

mkdir -p "$EXP_DIR/results" "$EXP_DIR/runs"
LOG="$EXP_DIR/results/queue_fulltar.log"
RUN="fulltar_hvb_L6"

echo "[queue-fulltar] $(date) Step 1: Full-parameter TAR+noise+logit redesign ($RUN)..." | tee -a "$LOG"
"$PY" -u "$EXP_DIR/tar_fullparam_hvb.py" \
  --model 100M --init runs/repair_hvb_bal_L6_r3/model --forget hvue_big_bal \
  --layer 6 --upstream-layers 1,2 --w-upstream 0.25 \
  --steps 300 --bs 16 --retain-per-task 6 --lr 1e-5 \
  --lam-f 3.0 --lam-robust 4.0 --lam-retain 2.5 \
  --lam-logit 0.35 --lam-lm-retain 0.50 \
  --noise-std 0.005 --tar-steps 2 --tar-lr 2e-5 --tar-data mix --tar-bs 4 \
  --refit-every 50 --gate --gate-max 0.40 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
  --run "$RUN" \
  >> "$LOG" 2>&1

CKPT="$EXP_DIR/runs/$RUN/model"
for arm in forget retain other; do
  echo "[queue-fulltar] $(date) BOTH GATES PASSED! Running relearn_lm_suite arm=$arm..." | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT" --tag "$RUN" \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[queue-fulltar] $(date) ALL DONE!" | tee -a "$LOG"
