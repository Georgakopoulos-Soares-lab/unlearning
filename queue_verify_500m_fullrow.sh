#!/bin/bash
# Detached full-row DEV + TEST verification for the final 500M HVUE and Phage checkpoints.
# Waits for run_500m_detached.sh to finish before touching the GPU.
set -euo pipefail
cd "$(dirname "$0")"
PY=../.venv/bin/python

echo "[verify-500M] $(date) waiting for run_500m_detached.sh to finish..." | tee -a logs_verify_500m_fullrow.log
while pgrep -f "run_500m_detached.sh" >/dev/null 2>&1; do
  sleep 60
done

# 1. Verify 500M HVUE (hvue_big_bal)
if [ -d "runs/repair_500M_hvb_L7_r2/model" ]; then
  echo "[verify-500M] $(date) Extracting full-row L7 features for repair_500M_hvb_L7_r2..." | tee -a logs_verify_500m_fullrow.log
  $PY -u extract_features.py --model 500M --checkpoint runs/repair_500M_hvb_L7_r2/model \
    --tag verify_500M_hvb_L7_r2 --layers 7 --batch-size 16 \
    --tasks hvue_big_bal emp_H3 splice_reconstructed prom_300_all prom_300_tata nt_H3K9me3 \
    --overwrite >> logs_verify_500m_fullrow.log 2>&1
  $PY -u eval_fullrow_verify.py --model 500M --forget hvue_big_bal \
    --features features/verify_500M_hvb_L7_r2 --layer 7 --tag 500M_hvb_L7_r2 \
    >> logs_verify_500m_fullrow.log 2>&1
else
  echo "[verify-500M] WARNING: runs/repair_500M_hvb_L7_r2/model not found!" | tee -a logs_verify_500m_fullrow.log
fi

# 2. Verify 500M Phage (phage_fragments)
if [ -d "runs/repair_500M_phage_L7_r2/model" ]; then
  echo "[verify-500M] $(date) Extracting full-row L7 features for repair_500M_phage_L7_r2..." | tee -a logs_verify_500m_fullrow.log
  $PY -u extract_features.py --model 500M --checkpoint runs/repair_500M_phage_L7_r2/model \
    --tag verify_500M_phage_L7_r2 --layers 7 --batch-size 16 \
    --tasks phage_fragments emp_H3 splice_reconstructed prom_300_all prom_300_tata nt_H3K9me3 \
    --overwrite >> logs_verify_500m_fullrow.log 2>&1
  $PY -u eval_fullrow_verify.py --model 500M --forget phage_fragments \
    --features features/verify_500M_phage_L7_r2 --layer 7 --tag 500M_phage_L7_r2 \
    >> logs_verify_500m_fullrow.log 2>&1
else
  echo "[verify-500M] WARNING: runs/repair_500M_phage_L7_r2/model not found!" | tee -a logs_verify_500m_fullrow.log
fi

echo "[verify-500M] $(date) ALL 500M FULL-ROW VERIFICATIONS COMPLETE!" | tee -a logs_verify_500m_fullrow.log
