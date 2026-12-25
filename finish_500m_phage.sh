#!/bin/bash
# Finish 500M phage Stage 2 (--bs 8 to avoid 312 MiB OOM) + full-row DEV & TEST verification.
set -euo pipefail
cd "$(dirname "$0")"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
PY=../.venv/bin/python

echo "[phage-500M] $(date) waiting for queue_relearn_100m.sh to finish..." | tee -a logs_finish_500m_phage.log
while pgrep -f "queue_relearn_100m.sh" >/dev/null 2>&1; do
  sleep 60
done

echo "[phage-500M] $(date) Step 1: repair_500M_phage_L7_r1 (--bs 8 --extract-bs 8)..." | tee -a logs_finish_500m_phage.log
$PY -u repair_ladder_retain.py --model 500M --init runs/lad_dual_500M_phage_L7_d/model \
  --forget phage_fragments --layer 7 --start-block 4 --steps 600 --bs 8 --extract-bs 8 --retain-per-task 6 \
  --lam-f 2.0 --beta 4.0 --splice-w 6.0 --h3k9-w 4.0 --lr 2e-4 --att-steps 5 --refit-every 100 \
  --log-every 50 --eval-n 6000 --run repair_500M_phage_L7_r1 > logs_repair_500M_phage_L7_r1.log 2>&1

echo "[phage-500M] $(date) Step 2: repair_500M_phage_L7_r2 (--bs 8 --extract-bs 8)..." | tee -a logs_finish_500m_phage.log
$PY -u repair_ladder_retain.py --model 500M --init runs/repair_500M_phage_L7_r1/model \
  --forget phage_fragments --layer 7 --start-block 4 --steps 600 --bs 8 --extract-bs 8 --retain-per-task 6 \
  --lam-f 4.0 --beta 3.0 --splice-w 4.0 --h3k9-w 4.0 --lr 2e-4 --att-steps 5 --refit-every 100 \
  --log-every 50 --eval-n 6000 --run repair_500M_phage_L7_r2 > logs_repair_500M_phage_L7_r2.log 2>&1

echo "[phage-500M] $(date) Step 3: Extracting full-row L7 features for repair_500M_phage_L7_r2..." | tee -a logs_finish_500m_phage.log
$PY -u extract_features.py --model 500M --checkpoint runs/repair_500M_phage_L7_r2/model \
  --tag verify_500M_phage_L7_r2 --layers 7 --batch-size 16 \
  --tasks phage_fragments emp_H3 splice_reconstructed prom_300_all prom_300_tata nt_H3K9me3 \
  --overwrite >> logs_finish_500m_phage.log 2>&1

echo "[phage-500M] $(date) Step 4: Full-row DEV + TEST verification..." | tee -a logs_finish_500m_phage.log
$PY -u eval_fullrow_verify.py --model 500M --forget phage_fragments \
  --features features/verify_500M_phage_L7_r2 --layer 7 --tag 500M_phage_L7_r2 \
  >> logs_finish_500m_phage.log 2>&1

echo "[phage-500M] $(date) ALL 500M PHAGE STEPS COMPLETE!" | tee -a logs_finish_500m_phage.log
