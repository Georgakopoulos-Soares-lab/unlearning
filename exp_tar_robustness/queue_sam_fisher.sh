#!/bin/bash
# Queued right after queue_fisher_orth.sh exits:
#   SAM (arXiv:2502.05374, Fan et al.) linf + exact Fisher/LDA + --orth-retain + fresh MLP256
#   3-metric TWO-STAGE gate (f_lin <= 0.40, f_mlp <= 0.40, ret_mean >= 0.75)
#   If both gates pass, runs relearn_lm_suite.py (forget, retain, other).
set -euo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

mkdir -p "$EXP_DIR/results" "$EXP_DIR/runs"
LOG="$EXP_DIR/results/queue_sam_fisher.log"
RUN="sam_fisher_L6_linf"

# Wait for currently running queue_fisher_orth.sh (if still alive)
if [ -f "$EXP_DIR/results/queue_fisher_orth.pid" ]; then
  WAIT_PID="$(cat "$EXP_DIR/results/queue_fisher_orth.pid")"
  if kill -0 "$WAIT_PID" 2>/dev/null; then
    echo "[queue-sam] $(date) waiting for queue_fisher_orth.sh (PID $WAIT_PID) to finish..." | tee -a "$LOG"
    while kill -0 "$WAIT_PID" 2>/dev/null; do
      sleep 30
    done
  fi
fi

echo "[queue-sam] $(date) Step 1: Training $RUN (SAM linf rho=2e-5 + Fisher/LDA + orth-retain)..." | tee -a "$LOG"
"$PY" -u "$EXP_DIR/sam_fisher_fullparam.py" \
  --model 100M --init runs/repair_hvb_bal_L6_r3/model --forget hvue_big_bal \
  --layer 6 --upstream-layers 1,2 --w-upstream 0.25 --orth-retain \
  --sam-norm linf --sam-rho 2e-5 \
  --steps 500 --bs 16 --retain-per-task 6 --lr 1.5e-5 \
  --lam-fisher 3.0 --lam-lda 3.5 --lam-mlp 2.5 --lam-retain 5.0 --ridge 0.3 \
  --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
  --run "$RUN" \
  >> "$LOG" 2>&1

CKPT="$EXP_DIR/runs/$RUN/model"
for arm in forget retain other; do
  echo "[queue-sam] $(date) BOTH GATES PASSED! Running relearn_lm_suite ($RUN) arm=$arm..." | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT" --tag "$RUN" \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[queue-sam] $(date) ALL DONE!" | tee -a "$LOG"
