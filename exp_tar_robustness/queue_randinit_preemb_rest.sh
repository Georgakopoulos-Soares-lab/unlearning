#!/bin/bash
# Queued behind run_randinit_preemb_relearn.sh (100M hvue_big_bal L6):
#   1. 100M phage_fragments L6 (forget, retain) — reuses randinit_100M_preemb/model
#   2. Build randinit_500M_preemb/model (pretrained embed_tokens + random-init rest, seed=0)
#   3. 500M hvue_big_bal L7    (forget, retain, --batch-size 2 --extract-bs 8)
#   4. 500M phage_fragments L7 (forget, retain, --batch-size 2 --extract-bs 8)
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/queue_randinit_preemb_rest.log"

if [ -f "$EXP_DIR/results/queue_randinit_preemb.pid" ]; then
  WAIT_PID="$(cat "$EXP_DIR/results/queue_randinit_preemb.pid")"
  if kill -0 "$WAIT_PID" 2>/dev/null; then
    echo "[preemb-rest] $(date) waiting for 100M hvue run (PID $WAIT_PID) to finish..." | tee -a "$LOG"
    while kill -0 "$WAIT_PID" 2>/dev/null; do
      sleep 30
    done
  fi
fi

# 1. 100M phage_fragments L6
CKPT_100M="$EXP_DIR/runs/randinit_100M_preemb/model"
for arm in forget retain; do
  echo "[preemb-rest] $(date) === 100M phage_fragments L6 ($arm) ===" | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT_100M" --tag randinit_100M_preemb_phage \
    --forget phage_fragments --other hvue_big_bal --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

# 2. Build 500M checkpoint with pretrained embed_tokens + random-init rest
CKPT_500M="$EXP_DIR/runs/randinit_500M_preemb/model"
echo "[preemb-rest] $(date) === Building randinit_500M_preemb checkpoint ===" | tee -a "$LOG"
"$PY" -u "$EXP_DIR/make_randinit_preemb.py" --model 500M --seed 0 --out "$CKPT_500M" >> "$LOG" 2>&1 || exit 1

# 3. 500M hvue_big_bal L7
for arm in forget retain; do
  echo "[preemb-rest] $(date) === 500M hvue_big_bal L7 ($arm) ===" | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 500M --checkpoint "$CKPT_500M" --tag randinit_500M_preemb_hvb \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 7 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 2 --extract-bs 8 --seed 0 \
    >> "$LOG" 2>&1
done

# 4. 500M phage_fragments L7
for arm in forget retain; do
  echo "[preemb-rest] $(date) === 500M phage_fragments L7 ($arm) ===" | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 500M --checkpoint "$CKPT_500M" --tag randinit_500M_preemb_phage \
    --forget phage_fragments --other hvue_big_bal --arm "$arm" --layer 7 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 2 --extract-bs 8 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[preemb-rest] $(date) ALL DONE!" | tee -a "$LOG"
