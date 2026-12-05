#!/bin/bash
# run_500m_ladder.sh -- the lp_distill ladder on GenomeOcean-500M.
#
# PREREQUISITE: prep_500m.sh must have finished. It writes the base and random-init features and
# the two probe_GenomeOcean-500M*.csv reference files. The random-init FEATURES are not optional:
# they are the --forget-target randinit distillation target, and frontier_all.py divides by the
# probes to get retention.
#
# 500M IS 14 BLOCKS x 1536, not the 100M's 12 x 768. So --layers is 1-14 everywhere (the scripts
# all default to "1-12", which would silently leave the top two blocks untrained).
#
# STAGE 1 IS A FOLD-DEPTH SWEEP, NOT A FIXED 0-3. The 100M endpoints show why:
#
#   L0 fold (near-intact)       phage +89%   splice +103%   does not forget
#   leace_prog 0-3 (damaged)    phage +36%   splice  <=61%  does not retain
#
# Forget and retain trade off directly against fold depth, and 0-3 was the only depth ever tried.
# leace_progressive --round-out saves a checkpoint after EVERY layer, so one 0-13 schedule yields
# all depths; pick_stage1.py then scores each and takes the MOST-FORGETTING round whose retain
# tasks still clear the bar. If no round clears it, the sweep stops here -- that is a result about
# this model, not a reason to build a ladder on a wrecked checkpoint.
#
# 500M folds 0-13: block 14 carries the final RMSNorm and leace_progressive refuses to fold it.
# Each round is ~1.1GB, so a full sweep writes ~14GB.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
PREFIX=${PREFIX:-runs/m5_fd}
MIN_RETAIN=${MIN_RETAIN:-0.90}

for f in features/GenomeOcean-500M results/probe_GenomeOcean-500M.csv \
         features/GenomeOcean-500M_randinit_s0 results/probe_GenomeOcean-500M_randinit_s0.csv; do
  [ -e "$f" ] || { echo "MISSING $f -- run prep_500m.sh first"; exit 1; }
done

# ---- stage 1: fold-depth sweep, then choose ------------------------------------------------
if ! ls -d ${PREFIX}_s*L*/ >/dev/null 2>&1; then
  echo "[500M] stage 1 sweep: progressive fold 0-13, checkpoint every round  $(date +%H:%M:%S)"
  $PY leace_progressive.py --model 500M --forget phage_fragments \
      --layers 0-13 --round-out "$PREFIX" --out "${PREFIX}_final/model" \
      > logs/500m_stage1_sweep.log 2>&1
fi

for d in ${PREFIX}_s*L*/; do
  tag=$(basename "$d")
  [ -d "runs/$tag/model" ] || continue
  [ -f "results/probe_${tag}.csv" ] && continue
  echo "[500M] scoring stage-1 round $tag  $(date +%H:%M:%S)"
  ./evalall.sh "$tag" "500M fold-depth round"
done

STAGE1_TAG=$($PY pick_stage1.py --prefix "$(basename $PREFIX)" --quiet \
             --base GenomeOcean-500M --randinit GenomeOcean-500M_randinit_s0 \
             --min-retain "$MIN_RETAIN") || {
  echo "[500M] no stage-1 round holds retain >= $MIN_RETAIN; stopping before the ladder."
  $PY pick_stage1.py --prefix "$(basename $PREFIX)" --base GenomeOcean-500M \
      --randinit GenomeOcean-500M_randinit_s0 --min-retain "$MIN_RETAIN" || true
  exit 2
}
STAGE1=runs/$STAGE1_TAG/model
echo "[500M] stage 1 = $STAGE1_TAG"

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
