#!/bin/bash
# run_regedit_heldout.sh -- layerwise regression erasure with an HONEST stopping probe, then the
# automatic follow-up (run_regedit_followup.sh).
#
# rel_all stopped each layer on a probe trained on the 4000 rows the eraser was fit to: in-sample
# for LEACE and 5x weaker than the 20000-row scorer, so it read ~0.1-0.15 AUROC optimistic and
# rel_all scored +48% forget despite every layer "reaching the floor". Here:
#   eraser fit   8000 train rows DISJOINT from the scorer's 20000 (--fit-outside-scorer)
#   stopping     probe trained on the scorer's 20000 rows, read on the FULL dev split
#   guard        a round that does not lower held-out dev AUROC by >= 0.005 is discarded
# Everything else as rel_all. Scores go ONLY to results/FRONTIER_REGEDIT_100M.tsv.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
NAME=${NAME:-rel_ho}
$PY regedit_layerwise.py --model 100M --fit-outside-scorer --n 8000 --probe-n 20000 \
    --n-eval 5000 --min-gain 0.005 --out "runs/$NAME/model" > "logs/${NAME}.log" 2>&1
MODEL=100M FRONTIER=FRONTIER_REGEDIT_100M.tsv ./evalall.sh "$NAME" \
    "REGEDIT layerwise 1-12, held-out fit (8000 outside scorer), 20000-row stopping probe, min-gain 0.005"
echo "[rel] DONE $(date '+%m-%d %H:%M')"
./run_regedit_followup.sh "$NAME"
