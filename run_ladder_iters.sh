#!/bin/bash
# run_ladder_iters.sh -- the retain ladder, re-run with the step budget scaled to the retain set.
#
# WHY. unlearn_randlabel.py samples ONE retain task per step (`rt = rng.choice(args.retain)`), so
# the original rungs split a FIXED 1500 steps across k tasks: ~750 each at lad2, ~300 each at lad5,
# against the full 1500 emp_H3 got in lp_distill. "Anchoring a task does not recover it" was
# therefore confounded with undertraining. Here steps = 1500 * k, so every retain task gets ~1500
# steps regardless of k.
#
# --forget-epochs is NOT optional. steps = min(ceil(len(f_order)/batch), max_steps) and one epoch
# of 20k phage rows at batch 8 is only 2500 steps, so a larger --max-steps is SILENTLY CAPPED
# unless the forget order is long enough. epochs = ceil(steps/2500).
#
# CAVEAT. The forget term fires every step while retain is sampled, so scaling steps by k also
# multiplies phage exposure by k. A lower phage number on these rungs is therefore NOT
# attributable to anchoring alone. Deliberate: --alpha-forget is left at 1.0, uncompensated.
#
# Everything else is lp_distill exactly: stage-1 init, randinit forget target, self retain anchor,
# layers 1-12, lr 3e-5, batch 8.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
# Stage 1 is a parameter now: the fold-depth sweep picks it, rather than the arbitrary 0-3 that
# every earlier rung inherited. NAME prefixes the rungs so a ladder on a new stage 1 does not
# collide with the lad*_it series built on leace_prog_L0to3_inner.
INIT=${INIT:-runs/leace_prog_L0to3_inner/model}
NAME=${NAME:-lad}
SUF=${SUF:-_it}
MODEL=${MODEL:-100M}
LAYERS=${LAYERS:-1-12}

run () {               # run <name> <steps> <epochs> <retain...>
  local name=$1 steps=$2 epochs=$3; shift 3
  if [ -d "runs/$name/model" ]; then echo "[ladder] $name exists, skipping"; return; fi
  echo "[ladder] === $name: steps=$steps epochs=$epochs retain='$*'  $(date +%H:%M:%S)"
  $PY unlearn_randlabel.py --model "$MODEL" \
      --init-checkpoint "$INIT" \
      --forget phage_fragments --retain "$@" \
      --forget-target randinit --retain-anchor self \
      --layers "$LAYERS" --max-steps "$steps" --forget-epochs "$epochs" \
      --lr 3e-5 --batch-size 8 --eval-every 500 \
      --run-name "$name" > "logs/${name}.log" 2>&1
  echo "[ladder] $name trained $(date +%H:%M:%S); scoring on all five retain tasks"
  ./evalall.sh "$name" "ladder rung, steps scaled to retain set"
}

# k=1 is included: a ladder on a NEW stage 1 needs its own single-task rung. On the original
# stage 1 that rung is lp_distill, which already exists and is skipped by the guard.
run ${NAME}1${SUF} 1500 1 emp_H3
run ${NAME}2${SUF} 3000 2 emp_H3 splice_reconstructed
run ${NAME}3${SUF} 4500 2 emp_H3 splice_reconstructed prom_300_all
run ${NAME}4${SUF} 6000 3 emp_H3 splice_reconstructed prom_300_all prom_300_tata
run ${NAME}5${SUF} 7500 3 emp_H3 splice_reconstructed prom_300_all prom_300_tata nt_H3K9me3

echo "[ladder] all rungs done $(date +%H:%M:%S)"
$PY frontier_all.py --show
