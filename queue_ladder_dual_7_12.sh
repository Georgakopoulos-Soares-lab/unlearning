#!/bin/bash
# Wait for the running ladder_dual (layers 1-6) to exit, verify L6_d exists, then continue layers 7-12.
set -euo pipefail
cd "$(dirname "$0")"
PY=../.venv/bin/python

echo "[queue] $(date) waiting for ladder_dual layers 1-6 to finish..." | tee -a logs_ladder_dual_queue.log
while pgrep -f "ladder_dual.py --layers 1,2,3,4,5,6 --rounds" >/dev/null 2>&1; do
  sleep 60
done

if [ ! -d "runs/ladder_dual_L6_d/model" ]; then
  echo "[queue] ERROR: runs/ladder_dual_L6_d/model not found; aborting!" | tee -a logs_ladder_dual_queue.log
  exit 1
fi

echo "[queue] $(date) L6_d verified; launching ladder_dual layers 7-12 (resuming from L6_d)..." | tee -a logs_ladder_dual_queue.log
$PY -u ladder_dual.py --layers 1,2,3,4,5,6,7,8,9,10,11,12 --rounds 80 --k 4 --target 0.40 --name ladder_dual >> logs_ladder_dual.log 2>&1
echo "[queue] $(date) ladder_dual layers 7-12 finished!" | tee -a logs_ladder_dual_queue.log
