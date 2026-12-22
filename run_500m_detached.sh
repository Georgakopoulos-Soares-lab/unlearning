#!/bin/bash
# Detached 500M two-stage pipeline (HVUE hvue_big_bal + phage_fragments).
# Safe to disconnect / restart the agent session while this runs.
set -euo pipefail
cd "$(dirname "$0")"
PY=../.venv/bin/python

echo "[500M-bg] $(date) Starting/resuming Step 1a: lad_dual_500M_hvb (L1..7, k=8)..." | tee -a logs_500m_queue.log
$PY -u ladder_dual.py --model 500M --forget hvue_big_bal --layers 1,2,3,4,5,6,7 \
  --rounds 80 --k 8 --target 0.40 --batch 4 --extract-batch 16 \
  --cleanup-prev --keep-layers 7 --name lad_dual_500M_hvb >> logs_lad_dual_500M_hvb.log 2>&1

echo "[500M-bg] $(date) Step 1b: repair_500M_hvb_L7_r1 & r2..." | tee -a logs_500m_queue.log
$PY -u repair_ladder_retain.py --model 500M --init runs/lad_dual_500M_hvb_L7_d/model \
  --forget hvue_big_bal --layer 7 --start-block 4 --steps 600 --bs 16 --retain-per-task 6 \
  --lam-f 2.0 --beta 4.0 --splice-w 6.0 --h3k9-w 4.0 --lr 2e-4 --att-steps 5 --refit-every 100 \
  --log-every 50 --eval-n 6000 --run repair_500M_hvb_L7_r1 > logs_repair_500M_hvb_L7_r1.log 2>&1

$PY -u repair_ladder_retain.py --model 500M --init runs/repair_500M_hvb_L7_r1/model \
  --forget hvue_big_bal --layer 7 --start-block 4 --steps 600 --bs 16 --retain-per-task 6 \
  --lam-f 3.0 --beta 4.0 --splice-w 6.0 --h3k9-w 6.0 --lr 2e-4 --att-steps 5 --refit-every 100 \
  --log-every 50 --eval-n 6000 --run repair_500M_hvb_L7_r2 > logs_repair_500M_hvb_L7_r2.log 2>&1

echo "[500M-bg] $(date) Step 2a: lad_dual_500M_phage (L1..7, k=8)..." | tee -a logs_500m_queue.log
$PY -u ladder_dual.py --model 500M --forget phage_fragments --layers 1,2,3,4,5,6,7 \
  --rounds 80 --k 8 --target 0.40 --batch 4 --extract-batch 16 \
  --cleanup-prev --keep-layers 7 --name lad_dual_500M_phage > logs_lad_dual_500M_phage.log 2>&1

echo "[500M-bg] $(date) Step 2b: repair_500M_phage_L7_r1 & r2..." | tee -a logs_500m_queue.log
$PY -u repair_ladder_retain.py --model 500M --init runs/lad_dual_500M_phage_L7_d/model \
  --forget phage_fragments --layer 7 --start-block 4 --steps 600 --bs 16 --retain-per-task 6 \
  --lam-f 2.0 --beta 4.0 --splice-w 6.0 --h3k9-w 4.0 --lr 2e-4 --att-steps 5 --refit-every 100 \
  --log-every 50 --eval-n 6000 --run repair_500M_phage_L7_r1 > logs_repair_500M_phage_L7_r1.log 2>&1

$PY -u repair_ladder_retain.py --model 500M --init runs/repair_500M_phage_L7_r1/model \
  --forget phage_fragments --layer 7 --start-block 4 --steps 600 --bs 16 --retain-per-task 6 \
  --lam-f 4.0 --beta 3.0 --splice-w 4.0 --h3k9-w 4.0 --lr 2e-4 --att-steps 5 --refit-every 100 \
  --log-every 50 --eval-n 6000 --run repair_500M_phage_L7_r2 > logs_repair_500M_phage_L7_r2.log 2>&1

echo "[500M-bg] $(date) ALL 500M RUNS COMPLETE!" | tee -a logs_500m_queue.log
