#!/bin/bash
# Detached 100M LM finetuning & relearning attack suite (unlearned vs random-init on exact same 4 corpora).
# Waits for finish_500m_phage.sh to exit before touching the GPU.
set -euo pipefail
cd "$(dirname "$0")"
PY=../.venv/bin/python

echo "[relearn-100M] $(date) waiting for finish_500m_phage.sh to finish..." | tee -a logs_relearn_100m.log
while pgrep -f "finish_500m_phage.sh" >/dev/null 2>&1; do
  sleep 60
done

CKPT="runs/repair_hvb_bal_L6_r3/model"
for arm in retain other mix forget; do
  echo "[relearn-100M] $(date) Running UNLEARNED ($CKPT) arm=$arm..." | tee -a logs_relearn_100m.log
  $PY -u relearn_lm_suite.py --model 100M --checkpoint "$CKPT" --tag unlearned_hvb_L6_r3 \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> logs_relearn_100m.log 2>&1

  echo "[relearn-100M] $(date) Running RANDOM-INIT arm=$arm..." | tee -a logs_relearn_100m.log
  $PY -u relearn_lm_suite.py --model 100M --random-init --tag randinit_100M \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> logs_relearn_100m.log 2>&1
done

echo "[relearn-100M] $(date) ALL 8 RELEARNING / RANDOM-SEQ LM RUNS COMPLETE!" | tee -a logs_relearn_100m.log
