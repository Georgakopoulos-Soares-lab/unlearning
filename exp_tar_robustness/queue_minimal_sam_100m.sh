#!/bin/bash
# Test the minimal 1-stage pipeline directly from pretrained GenomeOcean-100M:
#   - NO Stage 1 (--init base)
#   - NO L_LDA bank (--lam-lda 0.0)
#   - NO upstream auxiliary layers (--upstream-layers "")
#   - KEEP: full-param linf SAM (rho=2e-5), L_Fisher + refit L_MLP, Q_r (--orth-retain), 5-task L_r
# Runs on 100M hvue_big_bal L6 and 100M phage_fragments L6:
#   1. Train + 3-metric two-stage gate (~11 min each)
#   2. Full all-layer leakage audit (L0..L12, clean & after 10 retain FT steps, reusing cached refs!)
# Queued behind queue_relearn_all_layers.pid so it never collides on the GPU.
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/queue_minimal_sam_100m.log"
WAIT_FILE="$EXP_DIR/results/queue_relearn_all_layers.pid"

if [ -f "$WAIT_FILE" ]; then
  WAIT_PID="$(cat "$WAIT_FILE")"
  if kill -0 "$WAIT_PID" 2>/dev/null; then
    echo "[minimal-sam] $(date) waiting for queue_relearn_all_layers.sh (PID $WAIT_PID) to finish..." | tee -a "$LOG"
    while kill -0 "$WAIT_PID" 2>/dev/null; do
      sleep 30
    done
  fi
fi

# Format: RUN:FORGET:OTHER:REFS_TAG
for spec in \
  "minimal_100M_hvb_L6:hvue_big_bal:phage_fragments:sam_fisher_L6_linf" \
  "minimal_100M_phage_L6:phage_fragments:hvue_big_bal:sam_100M_phage_L6"; do
  IFS=':' read -r RUN FORGET OTHER REFS_TAG <<< "$spec"
  echo "[minimal-sam] $(date) === Step 1: Training $RUN (1-stage from base, no LDA, no L1/L2) ===" | tee -a "$LOG"
  "$PY" -u "$EXP_DIR/sam_fisher_fullparam.py" \
    --model 100M --init base --forget "$FORGET" \
    --layer 6 --upstream-layers "" --orth-retain \
    --sam-norm linf --sam-rho 2e-5 \
    --steps 500 --bs 16 --retain-per-task 6 --lr 1.5e-5 \
    --lam-fisher 3.0 --lam-lda 0.0 --lam-mlp 2.5 --lam-retain 5.0 --ridge 0.3 \
    --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
    --run "$RUN" \
    >> "$LOG" 2>&1 || true

  CKPT="$EXP_DIR/runs/$RUN/model"
  REFS="$EXP_DIR/results/diag_layers_${REFS_TAG}.json"
  echo "[minimal-sam] $(date) === Step 2 ($RUN): all-layer relearning (steps 0,10,25,50,100,200,400, forget & retain) ===" | tee -a "$LOG"
  for arm in forget retain; do
    "$PY" -u "$EXP_DIR/relearn_all_layers.py" \
      --model 100M --checkpoint "$CKPT" --tag "$RUN" \
      --forget "$FORGET" --other "$OTHER" --arm "$arm" \
      --target-layer 6 --refs-json "$REFS" \
      --schedule 0,10,25,50,100,200,400 --lr 1e-5 \
      --batch-size 4 --extract-bs 32 --seed 0 \
      >> "$LOG" 2>&1 || true
  done
done

echo "[minimal-sam] $(date) ALL DONE!" | tee -a "$LOG"
