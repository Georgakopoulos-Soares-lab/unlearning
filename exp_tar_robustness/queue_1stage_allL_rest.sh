#!/bin/bash
# Queued right behind queue_1stage_allL_then_phase3.sh (PID 2614030):
# Scales the winning 1-stage ALL-L SAM (--init base, all L0..L_max, --emb-lr-mult 10.0, --orth-retain)
# to the remaining 3 cells of the 2x2 matrix:
#   1. onestage_allL_100M_phage_L6  (100M phage_fragments, L0..L12)
#   2. onestage_allL_500M_hvb_L7    (500M hvue_big_bal,    L0..L14, grad-ckpt + cpu-offload-sam)
#   3. onestage_allL_500M_phage_L7  (500M phage_fragments, L0..L14, grad-ckpt + cpu-offload-sam)
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/queue_1stage_allL_rest.log"
WAIT_FILE="$EXP_DIR/results/queue_1stage_allL_then_phase3.pid"

if [ -f "$WAIT_FILE" ]; then
  WAIT_PID="$(cat "$WAIT_FILE")"
  if kill -0 "$WAIT_PID" 2>/dev/null; then
    echo "[1stage-rest] $(date) waiting for Phase 3 queue (PID $WAIT_PID) to finish..." | tee -a "$LOG"
    while kill -0 "$WAIT_PID" 2>/dev/null; do
      sleep 30
    done
  fi
fi

# 1. 100M phage_fragments (L0..L12)
RUN="onestage_allL_100M_phage_L6"
echo "[1stage-rest] $(date) === Step 1: Training $RUN ===" | tee -a "$LOG"
"$PY" -u "$EXP_DIR/sam_fisher_fullparam.py" \
  --model 100M --init base --forget phage_fragments \
  --layer 6 --upstream-layers 0,1,2,3,4,5,7,8,9,10,11,12 --w-upstream 0.30 --orth-retain \
  --sam-norm linf --sam-rho 2e-5 --emb-lr-mult 10.0 \
  --steps 500 --bs 16 --retain-per-task 6 --lr 1.5e-5 \
  --lam-fisher 3.0 --lam-lda 3.5 --lam-mlp 2.5 --lam-retain 5.0 --ridge 0.3 \
  --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
  --run "$RUN" >> "$LOG" 2>&1 || true

REFS="$EXP_DIR/results/diag_layers_sam_100M_phage_L6.json"
for arm in forget retain; do
  echo "[1stage-rest] $(date) === Relearn allL: $RUN/$arm ===" | tee -a "$LOG"
  "$PY" -u "$EXP_DIR/relearn_all_layers.py" \
    --model 100M --checkpoint "$EXP_DIR/runs/$RUN/model" --tag "$RUN" \
    --forget phage_fragments --other hvue_big_bal --arm "$arm" \
    --target-layer 6 --refs-json "$REFS" \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 \
    --batch-size 4 --extract-bs 32 --seed 0 >> "$LOG" 2>&1 || true
done

# 2 & 3. 500M hvue_big_bal & 500M phage_fragments (L0..L14)
for spec in \
  "onestage_allL_500M_hvb_L7:hvue_big_bal:phage_fragments:sam_500M_hvb_L7" \
  "onestage_allL_500M_phage_L7:phage_fragments:hvue_big_bal:sam_500M_phage_L7"; do
  IFS=':' read -r RUN FORGET OTHER REFS_TAG <<< "$spec"
  echo "[1stage-rest] $(date) === Training $RUN (500M ALL L0..L14, emb_lr_mult=10) ===" | tee -a "$LOG"
  "$PY" -u "$EXP_DIR/sam_fisher_fullparam.py" \
    --model 500M --init base --forget "$FORGET" \
    --layer 7 --upstream-layers 0,1,2,3,4,5,6,8,9,10,11,12,13,14 --w-upstream 0.30 --orth-retain \
    --sam-norm linf --sam-rho 2e-5 --emb-lr-mult 10.0 \
    --steps 500 --bs 4 --retain-per-task 2 --extract-bs 4 --lr 1.5e-5 \
    --lam-fisher 3.0 --lam-lda 3.5 --lam-mlp 2.5 --lam-retain 5.0 --ridge 0.3 \
    --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
    --grad-checkpoint --cpu-offload-sam --run "$RUN" >> "$LOG" 2>&1 || true

  REFS="$EXP_DIR/results/diag_layers_${REFS_TAG}.json"
  for arm in forget retain; do
    echo "[1stage-rest] $(date) === Relearn allL: $RUN/$arm ===" | tee -a "$LOG"
    "$PY" -u "$EXP_DIR/relearn_all_layers.py" \
      --model 500M --checkpoint "$EXP_DIR/runs/$RUN/model" --tag "$RUN" \
      --forget "$FORGET" --other "$OTHER" --arm "$arm" \
      --target-layer 7 --refs-json "$REFS" \
      --schedule 0,10,25,50,100,200,400 --lr 1e-5 \
      --batch-size 2 --extract-bs 8 --seed 0 >> "$LOG" 2>&1 || true
  done
done

echo "[1stage-rest] $(date) ALL DONE!" | tee -a "$LOG"
