#!/bin/bash
# Queued right after queue_500m_phage_relearn.sh exits:
#   Arm A: sgld_only_L6 (pure Langevin dynamics replacing SAM, sam_rho=0.0, T=1e-5->2e-6)
#   Arm B: sam_sgld_L6  (SAM linf rho=2e-5 + Langevin T=1e-5->2e-6 combined)
# Both run on 100M hvue_big_bal (L6) for apples-to-apples comparison against sam_fisher_L6_linf!
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/queue_sgld.log"

if [ -f "$EXP_DIR/results/queue_500m_phage_relearn.pid" ]; then
  WAIT_PID="$(cat "$EXP_DIR/results/queue_500m_phage_relearn.pid")"
  if kill -0 "$WAIT_PID" 2>/dev/null; then
    echo "[queue-sgld] $(date) waiting for queue_500m_phage_relearn.sh (PID $WAIT_PID) to finish..." | tee -a "$LOG"
    while kill -0 "$WAIT_PID" 2>/dev/null; do
      sleep 30
    done
  fi
fi

for spec in "0.0:sgld_only_L6" "2e-5:sam_sgld_L6"; do
  RHO="${spec%%:*}"
  RUN="${spec##*:}"
  echo "[queue-sgld] $(date) === Step 1: Training $RUN (sam_rho=$RHO, sgld T=1e-5->2e-6, orth-retain) ===" | tee -a "$LOG"
  "$PY" -u "$EXP_DIR/sgld_fisher_fullparam.py" \
    --model 100M --init runs/repair_hvb_bal_L6_r3/model --forget hvue_big_bal \
    --layer 6 --upstream-layers 1,2 --w-upstream 0.25 --orth-retain \
    --sam-norm linf --sam-rho "$RHO" \
    --sgld-temp-start 1e-5 --sgld-temp-end 2e-6 \
    --steps 500 --bs 16 --retain-per-task 6 --lr 1.5e-5 \
    --lam-fisher 3.0 --lam-lda 3.5 --lam-mlp 2.5 --lam-retain 5.0 --ridge 0.3 \
    --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
    --run "$RUN" \
    >> "$LOG" 2>&1 || true

  CKPT="$EXP_DIR/runs/$RUN/model"
  for arm in forget retain; do
    echo "[queue-sgld] $(date) === Step 2 ($RUN/$arm): relearn_lm_suite ===" | tee -a "$LOG"
    "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
      --model 100M --checkpoint "$CKPT" --tag "$RUN" \
      --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
      --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
      >> "$LOG" 2>&1
  done
done

echo "[queue-sgld] $(date) ALL DONE!" | tee -a "$LOG"
