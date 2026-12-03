#!/bin/bash
# GRIN (task-loss saliency + noise sweep + retain fine-tune) -> full per-layer probes of both checkpoints.
#   RUN=grin_100M_phage_emp GRIN_ARGS="--topk 0.01" bash run_grin.sh
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
MODEL=${MODEL:-100M}
RUN=${RUN:-grin_${MODEL}_phage_emp}
GRIN_ARGS=${GRIN_ARGS:-""}
mkdir -p logs
$PY grin_unlearn.py --model "$MODEL" --run-name "$RUN" $GRIN_ARGS 2>&1 | tee "logs/${RUN}_train.log"
for STAGE in noised finetuned; do
  $PY extract_features.py --model "$MODEL" --checkpoint "runs/$RUN/$STAGE" --tag "${RUN}_${STAGE}" 2>&1 | tee "logs/${RUN}_${STAGE}_extract.log"
  $PY probe_layers.py --tags "GenomeOcean-${MODEL}" "${RUN}_${STAGE}" --out "PROBE_AUROC_${RUN}_${STAGE}.md" 2>&1 | tee "logs/${RUN}_${STAGE}_probe.log"
done
