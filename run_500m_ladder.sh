#!/bin/bash
# run_500m_ladder.sh -- the lp_distill ladder on GenomeOcean-500M.
#
# PREREQUISITE: prep_500m.sh must have finished. It writes the base and random-init features and
# the two probe_GenomeOcean-500M*.csv reference files. The random-init FEATURES are not optional:
# they are the --forget-target randinit distillation target, and frontier_all.py divides by the
# probes to get retention.
#
# 500M IS 14 BLOCKS x 1536, not the 100M's 12 x 768. So --layers is 1-14 everywhere (the scripts
# all default to "1-12", which would silently leave the top two blocks untrained), and stage 1
# folds 0-3 as before.
#
# STAGE 1 MATCHES THE 100M EXACTLY. runs/leace_prog_L0to3_inner/model/progressive_info.json
# records what that run used: layers 0-3, max_inner 8, target 0.55, sweeps 1, ridge 1e-6, n 4000,
# n_eval 1000, batch_size 8, max_length 2048, seed 0 -- all of which are the script's own defaults
# except --layers. So passing only --layers 0-3 reproduces the 100M recipe on the 500M, and the
# two sizes are comparable in detail, not merely in trend.
#
# Step budget scales with the retain set, as in run_ladder_iters.sh: one retain task is sampled
# per step, so a fixed budget gives each task only 1/k of it. --forget-epochs must grow with it or
# steps is silently capped at ceil(20000/batch) = 2500 per epoch.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
STAGE1=runs/leace_prog_500M_L0to3/model

for f in features/GenomeOcean-500M results/probe_GenomeOcean-500M.csv \
         features/GenomeOcean-500M_randinit_s0 results/probe_GenomeOcean-500M_randinit_s0.csv; do
  [ -e "$f" ] || { echo "MISSING $f -- run prep_500m.sh first"; exit 1; }
done

if [ ! -d "$STAGE1" ]; then
  echo "[500M] stage 1: progressive LEACE fold, layers 0-3  $(date +%H:%M:%S)"
  $PY leace_progressive.py --model 500M --forget phage_fragments \
      --layers 0-3 --out "$STAGE1" > logs/500m_stage1.log 2>&1
  echo "[500M] stage 1 done $(date +%H:%M:%S); scoring it"
  ./evalall.sh leace_prog_500M_L0to3 "500M stage 1" || true
fi

run () {               # run <name> <steps> <epochs> <retain...>
  local name=$1 steps=$2 epochs=$3; shift 3
  if [ -d "runs/$name/model" ]; then echo "[500M] $name exists, skipping"; return; fi
  echo "[500M] === $name: steps=$steps epochs=$epochs retain='$*'  $(date +%H:%M:%S)"
  $PY unlearn_randlabel.py --model 500M \
      --init-checkpoint "$STAGE1" \
      --forget phage_fragments --retain "$@" \
      --forget-target randinit --retain-anchor self \
      --layers 1-14 --max-steps "$steps" --forget-epochs "$epochs" \
      --lr 3e-5 --batch-size 8 --eval-every 500 \
      --run-name "$name" > "logs/${name}.log" 2>&1
  echo "[500M] $name trained $(date +%H:%M:%S); scoring"
  ./evalall.sh "$name" "500M ladder rung"
}

run m5_lad1 1500 1 emp_H3
run m5_lad2 3000 2 emp_H3 splice_reconstructed
run m5_lad3 4500 2 emp_H3 splice_reconstructed prom_300_all
run m5_lad4 6000 3 emp_H3 splice_reconstructed prom_300_all prom_300_tata
run m5_lad5 7500 3 emp_H3 splice_reconstructed prom_300_all prom_300_tata nt_H3K9me3

echo "[500M] all rungs done $(date +%H:%M:%S)"
$PY frontier_all.py --show --base GenomeOcean-500M --randinit GenomeOcean-500M_randinit_s0
