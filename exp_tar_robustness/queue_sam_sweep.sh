#!/bin/bash
# Fast 2-point SAM linf rho sweep (5e-6, 1e-5) with stronger retain anchor (lam_retain=10.0)
# Runs both sweep points even if the first stops at the gate (exit 2).
# Any point passing ALL 3 metrics at BOTH step 0 & step 10 automatically runs relearn_lm_suite (forget, retain, other).
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

mkdir -p "$EXP_DIR/results" "$EXP_DIR/runs"
LOG="$EXP_DIR/results/queue_sam_sweep.log"

for spec in "5e-6:sam_rho5e6_r10" "1e-5:sam_rho1e5_r10"; do
  RHO="${spec%%:*}"
  RUN="${spec##*:}"
  echo "[sam-sweep] $(date) === Training $RUN (sam_rho=$RHO, lam_retain=10.0, orth_retain) ===" | tee -a "$LOG"
  "$PY" -u "$EXP_DIR/sam_fisher_fullparam.py" \
    --model 100M --init runs/repair_hvb_bal_L6_r3/model --forget hvue_big_bal \
    --layer 6 --upstream-layers 1,2 --w-upstream 0.25 --orth-retain \
    --sam-norm linf --sam-rho "$RHO" \
    --steps 500 --bs 16 --retain-per-task 6 --lr 1.5e-5 \
    --lam-fisher 3.0 --lam-lda 3.5 --lam-mlp 2.5 --lam-retain 10.0 --ridge 0.3 \
    --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
    --run "$RUN" \
    >> "$LOG" 2>&1
  RC=$?
  echo "[sam-sweep] $(date) $RUN finished rc=$RC" | tee -a "$LOG"

  if [ "$RC" -eq 0 ]; then
    CKPT="$EXP_DIR/runs/$RUN/model"
    for arm in forget retain other; do
      echo "[sam-sweep] $(date) $RUN PASSED BOTH GATES! Running relearn_lm_suite arm=$arm..." | tee -a "$LOG"
      "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
        --model 100M --checkpoint "$CKPT" --tag "$RUN" \
        --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
        --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
        >> "$LOG" 2>&1
    done
  fi
done

echo "[sam-sweep] $(date) ALL DONE!" | tee -a "$LOG"
