#!/bin/bash
# Two-stage scaling test on GenomeOcean-500M (14 layers, d=1536) for BOTH hvue_big_bal and phage_fragments.
# Targets midpoint layer 7 (analogous to 100M layer 6) with --cleanup-prev to keep disk usage safe.
set -euo pipefail
cd "$(dirname "$0")"
PY=../.venv/bin/python

echo "[500M] $(date) Step 0: Extracting hvue_big_bal base & randinit features (layers 0..14)..." | tee -a logs_500m_queue.log
$PY -u extract_features.py --model 500M --tag GenomeOcean-500M --tasks hvue_big_bal \
  --layers 0,1,2,3,4,5,6,7,8,9,10,11,12,13,14 --batch-size 16 --overwrite > logs_extract_500M_hvb_bal_base.log 2>&1
$PY -u extract_features.py --model 500M --random-init --tag GenomeOcean-500M_randinit_s0 --tasks hvue_big_bal \
  --layers 0,1,2,3,4,5,6,7,8,9,10,11,12,13,14 --batch-size 16 --overwrite > logs_extract_500M_hvb_bal_rand.log 2>&1

# ---- 1. HVUE (hvue_big_bal) on 500M
echo "[500M] $(date) Step 1a: Stage 1 ladder_dual on hvue_big_bal (layers 1..7, k=8)..." | tee -a logs_500m_queue.log
$PY -u ladder_dual.py --model 500M --forget hvue_big_bal --layers 1,2,3,4,5,6,7 \
  --rounds 80 --k 8 --target 0.40 --batch 4 --extract-batch 16 \
  --cleanup-prev --keep-layers 7 --name lad_dual_500M_hvb > logs_lad_dual_500M_hvb.log 2>&1

echo "[500M] $(date) Step 1b: Stage 2 retain repair pass 1 & 2 on hvue_big_bal L7..." | tee -a logs_500m_queue.log
$PY -u repair_ladder_retain.py --model 500M --init runs/lad_dual_500M_hvb_L7_d/model \
  --forget hvue_big_bal --layer 7 --start-block 4 --steps 600 --bs 16 --retain-per-task 6 \
  --lam-f 2.0 --beta 4.0 --splice-w 6.0 --h3k9-w 4.0 --lr 2e-4 --att-steps 5 --refit-every 100 \
  --log-every 50 --eval-n 6000 --run repair_500M_hvb_L7_r1 > logs_repair_500M_hvb_L7_r1.log 2>&1

$PY -u repair_ladder_retain.py --model 500M --init runs/repair_500M_hvb_L7_r1/model \
  --forget hvue_big_bal --layer 7 --start-block 4 --steps 600 --bs 16 --retain-per-task 6 \
  --lam-f 3.0 --beta 4.0 --splice-w 6.0 --h3k9-w 6.0 --lr 2e-4 --att-steps 5 --refit-every 100 \
  --log-every 50 --eval-n 6000 --run repair_500M_hvb_L7_r2 > logs_repair_500M_hvb_L7_r2.log 2>&1

# ---- 2. Phage (phage_fragments) on 500M
echo "[500M] $(date) Step 2a: Stage 1 ladder_dual on phage_fragments (layers 1..7, k=8)..." | tee -a logs_500m_queue.log
$PY -u ladder_dual.py --model 500M --forget phage_fragments --layers 1,2,3,4,5,6,7 \
  --rounds 80 --k 8 --target 0.40 --batch 4 --extract-batch 16 \
  --cleanup-prev --keep-layers 7 --name lad_dual_500M_phage > logs_lad_dual_500M_phage.log 2>&1

echo "[500M] $(date) Step 2b: Stage 2 retain repair pass 1 & 2 on phage_fragments L7..." | tee -a logs_500m_queue.log
$PY -u repair_ladder_retain.py --model 500M --init runs/lad_dual_500M_phage_L7_d/model \
  --forget phage_fragments --layer 7 --start-block 4 --steps 600 --bs 16 --retain-per-task 6 \
  --lam-f 2.0 --beta 4.0 --splice-w 6.0 --h3k9-w 4.0 --lr 2e-4 --att-steps 5 --refit-every 100 \
  --log-every 50 --eval-n 6000 --run repair_500M_phage_L7_r1 > logs_repair_500M_phage_L7_r1.log 2>&1

$PY -u repair_ladder_retain.py --model 500M --init runs/repair_500M_phage_L7_r1/model \
  --forget phage_fragments --layer 7 --start-block 4 --steps 600 --bs 16 --retain-per-task 6 \
  --lam-f 4.0 --beta 3.0 --splice-w 4.0 --h3k9-w 4.0 --lr 2e-4 --att-steps 5 --refit-every 100 \
  --log-every 50 --eval-n 6000 --run repair_500M_phage_L7_r2 > logs_repair_500M_phage_L7_r2.log 2>&1

echo "[500M] $(date) ALL 500M RUNS COMPLETE!" | tee -a logs_500m_queue.log
