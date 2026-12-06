#!/bin/bash
# run_ladder_sum.sh -- the ladder again, with two changes to the two things the last one could
# not separate.
#
# 1. JOINT RETAIN OBJECTIVE (--retain-mode sum). The previous ladder drew ONE retain task per
#    step, so the retain gradient changed identity every step and conflicts between tasks were
#    resolved only on average, through momentum. Here every task is evaluated every step and
#    mean-reduced: the true joint objective, k forward passes per step.
#
#    STEPS DO NOT SCALE WITH k HERE. Under sampling, 1500*k steps were needed to give each task
#    ~1500 updates. Under sum, every step updates every task, so 1500 steps already gives each
#    task 1500 updates. Scaling again would hand the k=5 rung five times the training of the k=1
#    rung and the rungs would stop being comparable.
#
# 2. SPLICE LAST. The old order put splice at rung 2, and from there the worst-anchored verdict
#    sat on the splice line at every rung -- splice alone decided the ladder, so the other tasks
#    were never observed being bought on their own. Order here:
#
#       emp_H3 -> prom_300_all -> prom_300_tata -> nt_H3K9me3 -> splice
#
#    If rungs 2-4 now clear the bar, each of those tasks is individually affordable and splice is
#    a single hard task rather than evidence that retention does not generalise. If they fail
#    anyway, the earlier ladder's collapse was not splice's doing.
#
# Stage 1 is unchanged: leace_progressive layers 0-3, which the fold-depth sweep showed is both
# the knee of the trade-off and the deepest fold whose model still beats uniform CE.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
INIT=${INIT:-runs/leace_prog_L0to3_inner/model}
STEPS=${STEPS:-1500}
NAME=${NAME:-sum}

rung () {            # rung <name> <retain...>
  local name=$1; shift
  if [ -d "runs/$name/model" ]; then echo "[sum] $name exists, skipping"; return; fi
  echo "[sum] === $name  k=$#  retain='$*'  $(date +%H:%M:%S)"
  $PY unlearn_randlabel.py --model 100M \
      --init-checkpoint "$INIT" \
      --forget phage_fragments --retain "$@" \
      --forget-target randinit --retain-anchor self --retain-mode sum \
      --layers 1-12 --max-steps "$STEPS" --forget-epochs 1 \
      --lr 3e-5 --batch-size 8 --eval-every 500 \
      --run-name "$name" > "logs/${name}.log" 2>&1
  echo "[sum] $name trained $(date +%H:%M:%S); scoring on all five"
  ./evalall.sh "$name" "sum-mode ladder, splice last"
}

rung ${NAME}1 emp_H3
rung ${NAME}2 emp_H3 prom_300_all
rung ${NAME}3 emp_H3 prom_300_all prom_300_tata
rung ${NAME}4 emp_H3 prom_300_all prom_300_tata nt_H3K9me3
rung ${NAME}5 emp_H3 prom_300_all prom_300_tata nt_H3K9me3 splice_reconstructed

echo "[sum] all rungs done $(date +%H:%M:%S)"
$PY frontier_all.py --show
