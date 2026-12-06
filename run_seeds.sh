#!/bin/bash
# run_seeds.sh -- seed replicates for the two rungs whose conclusions depend on them.
#
# WHY. Two independent pairs put this pipeline's run-to-run noise at roughly +/-8 points forget,
# +/-4 emp_H3, +/-10 nt_H3K9me3:
#
#   lp_distill vs dsw_L3   same depth, same k=1 recipe:  36/88/53  vs  34/84/58
#   lad5       vs lad5_s1  same config, different seed:  28/85/59  vs  20/84/57
#
# Several reported differences are inside that band -- including "lp_distill is 0.003 AUROC from
# qualifying", which cannot be asserted from one run. These replicates put a range on the two
# numbers the report actually rests on.
#
# WHY ONLY TWO RUNGS. 5 rungs x 3 seeds = 15 runs, and at k=5 every step costs 5 retain forward
# passes. The endpoints carry the conclusions: k=1 is the deliverable, k=5 carries the claim that
# splice never recovers. The middle rungs differ from each other by less than the noise anyway,
# which is itself a finding and not something more seeds would change.
#
# WHAT THIS DOES NOT MEASURE. --seed drives stage 2 only: the label scramble and the batch order.
# Stage 1 is a fixed checkpoint here, so stage-1 variance -- which the lp_distill/dsw_L3 gap shows
# is real, since those two folds were procedurally identical -- is NOT captured. The ranges below
# are therefore a LOWER bound on total pipeline variance.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
INIT=${INIT:-runs/leace_prog_L0to3_inner/model}

rung () {            # rung <name> <seed> <retain...>
  local name=$1 seed=$2; shift 2
  if [ -d "runs/$name/model" ]; then echo "[seed] $name exists, skipping"; return; fi
  echo "[seed] === $name  seed=$seed  k=$#  $(date +%H:%M:%S)"
  $PY unlearn_randlabel.py --model 100M \
      --init-checkpoint "$INIT" \
      --forget phage_fragments --retain "$@" \
      --forget-target randinit --retain-anchor self --retain-mode sum \
      --layers 1-12 --max-steps 1500 --forget-epochs 1 --seed "$seed" \
      --lr 3e-5 --batch-size 8 --eval-every 500 \
      --run-name "$name" > "logs/${name}.log" 2>&1
  echo "[seed] $name trained $(date +%H:%M:%S); scoring"
  ./evalall.sh "$name" "seed replicate"
}

# seed 0 is the sum*-ladder run itself (sum1, sum5); these add two more each.
for s in 1 2; do rung sum1_s${s} $s emp_H3; done
for s in 1 2; do rung sum5_s${s} $s emp_H3 prom_300_all prom_300_tata nt_H3K9me3 splice_reconstructed; done

echo "[seed] done $(date +%H:%M:%S)"
$PY frontier_all.py --show
