#!/bin/bash
# Progressive GRIN (cumulative top-k noise until forget ~ randinit, retain fine-tune until retain ~ base)
# -> full per-layer probes + best-layer summary of both checkpoints.
#   RUN=grin_prog_100M_phage_emp GRIN_ARGS="--topk 0.01 --sigmas 1,2,4,8,16,32" bash run_grin_prog.sh
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
MODEL=${MODEL:-100M}
RUN=${RUN:-grin_prog_${MODEL}_phage_emp}
GRIN_ARGS=${GRIN_ARGS:-""}
mkdir -p logs
$PY grin_progressive.py --model "$MODEL" --run-name "$RUN" $GRIN_ARGS 2>&1 | tee "logs/${RUN}_train.log"
for STAGE in noised finetuned; do
  $PY extract_features.py --model "$MODEL" --checkpoint "runs/$RUN/$STAGE" --tag "${RUN}_${STAGE}" 2>&1 | tee "logs/${RUN}_${STAGE}_extract.log"
  $PY probe_layers.py --tags "GenomeOcean-${MODEL}" "${RUN}_${STAGE}" --out "PROBE_AUROC_${RUN}_${STAGE}.md" 2>&1 | tee "logs/${RUN}_${STAGE}_probe.log"
done
$PY best_layer_summary.py --tags "${RUN}_noised" "${RUN}_finetuned" --out "BEST_LAYER_${RUN}.md" 2>&1 | tail -6
echo ALL DONE
