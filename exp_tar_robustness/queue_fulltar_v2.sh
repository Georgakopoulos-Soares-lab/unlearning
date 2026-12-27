#!/bin/bash
# Full-parameter TAR+noise ablation v2:
#   - drops --lam-lm-retain (0.0) and --lam-logit (0.0) so nothing pulls back down the retain LM gradient
#   - raises forget pressure: --lam-f 6.0 --lam-robust 6.0 --lam-retain 2.0 --lr 2e-5
#   - TWO-STAGE gate (step 0 & after 10 steps retain LM FT <= 0.40) before running relearn_lm_suite
set -euo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

mkdir -p "$EXP_DIR/results" "$EXP_DIR/runs"
LOG="$EXP_DIR/results/queue_fulltar_v2.log"
RUN="fulltar_hvb_L6_v2"

echo "[queue-fulltar-v2] $(date) Step 1: Full-parameter TAR+noise v2 ($RUN)..." | tee -a "$LOG"
"$PY" -u "$EXP_DIR/tar_fullparam_hvb.py" \
  --model 100M --init runs/repair_hvb_bal_L6_r3/model --forget hvue_big_bal \
  --layer 6 --upstream-layers 1,2 --w-upstream 0.25 \
  --steps 300 --bs 16 --retain-per-task 6 --lr 2e-5 \
  --lam-f 6.0 --lam-robust 6.0 --lam-retain 2.0 \
  --lam-logit 0.0 --lam-lm-retain 0.0 \
  --noise-std 0.005 --tar-steps 2 --tar-lr 2e-5 --tar-data mix --tar-bs 4 \
  --refit-every 50 --gate --gate-max 0.40 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
  --run "$RUN" \
  >> "$LOG" 2>&1

CKPT="$EXP_DIR/runs/$RUN/model"
for arm in forget retain other; do
  echo "[queue-fulltar-v2] $(date) BOTH GATES PASSED! Running relearn_lm_suite arm=$arm..." | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT" --tag "$RUN" \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[queue-fulltar-v2] $(date) ALL DONE!" | tee -a "$LOG"
