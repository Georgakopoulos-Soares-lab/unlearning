#!/bin/bash
# Full benchmark: extract features + LEACE for each model, pretrained and random init.
#   bash run_all.sh                 # 100M and 500M (default)
#   MODELS="4B" EXTRACT_ARGS="--batch-size 4" bash run_all.sh
#   RUN_LEACE=0 bash run_all.sh     # extraction only
#   FORGETS="phage_fragments my_second_set" bash run_all.sh
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
MODELS=${MODELS:-"100M 500M"}
FORGETS=${FORGETS:-"phage_fragments"}
SEEDS=${SEEDS:-"0"}                 # random-init seeds
EXTRACT_ARGS=${EXTRACT_ARGS:-""}
RUN_LEACE=${RUN_LEACE:-1}            # RUN_LEACE=0 -> feature extraction only
mkdir -p logs
[ -f data/phage_fragments/train.csv ] || $PY prepare_data.py

for M in $MODELS; do
  TAGS="GenomeOcean-${M}"
  $PY extract_features.py --model "$M" $EXTRACT_ARGS 2>&1 | tee -a "logs/extract_${M}.log"
  for S in $SEEDS; do
    $PY extract_features.py --model "$M" --random-init --seed "$S" $EXTRACT_ARGS 2>&1 | tee -a "logs/extract_${M}_randinit_s${S}.log"
    TAGS="$TAGS GenomeOcean-${M}_randinit_s${S}"
  done
  [ "$RUN_LEACE" = 1 ] || continue
  for T in $TAGS; do
    for F in $FORGETS; do
      $PY run_leace.py --tag "$T" --forget "$F" --mlp 2>&1 | tee "logs/leace_${T}__${F}.log"
    done
  done
  $PY summarize.py
done
