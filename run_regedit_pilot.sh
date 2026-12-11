#!/bin/bash
# run_regedit_pilot.sh -- layer-1 regression-edit pilot (regedit_pilot.py), then the standard
# scorecard. Scores go ONLY to results/FRONTIER_REGEDIT_100M.tsv, never to the ladder tables.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
$PY regedit_pilot.py --model 100M --layer 1 > logs/re1_pilot.log 2>&1
for v in all forget; do
  MODEL=100M FRONTIER=FRONTIER_REGEDIT_100M.tsv ./evalall.sh "re1_$v" "REGEDIT pilot: layer-1 erase via block-0 down_proj, variant=$v"
done
echo "[re] PILOT DONE $(date '+%m-%d %H:%M')"
