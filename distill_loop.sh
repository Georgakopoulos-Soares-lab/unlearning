#!/bin/bash
# Outer loop: erase the direction the model currently has, not the one it started with.
#   ROUNDS=3 NAME=dl bash distill_loop.sh [extra args to unlearn_randlabel.py]
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
ROUNDS=${ROUNDS:-3}; NAME=${NAME:-dl}; STEPS=${STEPS:-1500}; LR=${LR:-1e-5}
PREV_TAG=GenomeOcean-100M; CKPT=""
for r in $(seq 1 $ROUNDS); do
  T=${NAME}_r${r}
  $PY unlearn_randlabel.py --run-name $T --forget phage_fragments --retain emp_H3 \
      --forget-target leace --retain-anchor self --layers 1-12 --batch-size 8 \
      --max-steps $STEPS --lr $LR --eval-every 500 --forget-tag $PREV_TAG \
      ${CKPT:+--init-checkpoint $CKPT} "$@" > logs/${T}.log 2>&1
  bash evalrun.sh $T "distill-loop round $r (eraser fit on $PREV_TAG)"
  CKPT=runs/$T/model; PREV_TAG=$T     # next round erases THIS round's regrown direction
done
