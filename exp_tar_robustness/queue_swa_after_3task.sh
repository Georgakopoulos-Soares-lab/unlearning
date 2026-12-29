#!/bin/bash
# Queued right after queue_sam_3task.sh exits:
#   1. swa_only_L6      : pure SWA smoothing (sam_rho=0.0, swa=250:500:25) + Fisher/LDA + orth-retain
#   2. sam_swa_L6_linf  : SAM linf (rho=2e-5) + SWA combined (swa=250:500:25) + Fisher/LDA + orth-retain
# Both evaluate the 3-metric two-stage gate AND run full 400-step relearn_lm_suite (forget & retain).
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

mkdir -p "$EXP_DIR/results" "$EXP_DIR/runs"
LOG="$EXP_DIR/results/queue_swa.log"

# Wait for queue_sam_3task.sh (PID 2156015) to finish
if [ -f "$EXP_DIR/results/queue_sam_3task.pid" ]; then
  WAIT_PID="$(cat "$EXP_DIR/results/queue_sam_3task.pid")"
  if kill -0 "$WAIT_PID" 2>/dev/null; then
    echo "[queue-swa] $(date) waiting for queue_sam_3task.sh (PID $WAIT_PID) to finish..." | tee -a "$LOG"
    while kill -0 "$WAIT_PID" 2>/dev/null; do
      sleep 30
    done
  fi
fi

for spec in "0.0:swa_only_L6" "2e-5:sam_swa_L6_linf"; do
  RHO="${spec%%:*}"
  RUN="${spec##*:}"
  echo "[queue-swa] $(date) === Step 1: Training $RUN (sam_rho=$RHO, swa=250:500:25, orth-retain) ===" | tee -a "$LOG"
  "$PY" -u "$EXP_DIR/swa_fisher_fullparam.py" \
    --model 100M --init runs/repair_hvb_bal_L6_r3/model --forget hvue_big_bal \
    --layer 6 --upstream-layers 1,2 --w-upstream 0.25 --orth-retain \
    --sam-norm linf --sam-rho "$RHO" --swa-start 250 --swa-every 25 \
    --steps 500 --bs 16 --retain-per-task 6 --lr 1.5e-5 \
    --lam-fisher 3.0 --lam-lda 3.5 --lam-mlp 2.5 --lam-retain 5.0 --ridge 0.3 \
    --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
    --run "$RUN" \
    >> "$LOG" 2>&1 || true

  CKPT="$EXP_DIR/runs/$RUN/model"
  for arm in forget retain; do
    echo "[queue-swa] $(date) === Step 2 ($RUN/$arm): relearn_lm_suite ===" | tee -a "$LOG"
    "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
      --model 100M --checkpoint "$CKPT" --tag "$RUN" \
      --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
      --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
      >> "$LOG" 2>&1
  done
done

echo "[queue-swa] $(date) ALL DONE!" | tee -a "$LOG"
