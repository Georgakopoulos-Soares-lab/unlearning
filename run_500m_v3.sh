#!/bin/bash
# run_500m_v3.sh -- the 500M run. v3 drops the per-depth screening evals (see the screen
# loop): they cost ~4.6h and the depth rule only needs CE, which training already prints.
#
# WHAT THE 100M TAUGHT US, and how each lesson changes this script:
#
#  * The usable fold depth is bounded by GENERATIVE COLLAPSE, not by the probe. At 100M, depth 3
#    was the deepest fold whose model still beat uniform next-token CE (8.32 = ln 4096); depth 4
#    was already at 8.95 and depth 6 at 9.17, i.e. worse than guessing. Everything past that
#    "forgets" only because linear probes are scale-invariant and read damage as selectivity.
#    So: fold only 0-5, not 0-13. The 100M optimum was depth 3 of 12 blocks; 0-5 of 14 brackets
#    the same region with room either side, and skips twelve hours of folding corpses.
#
#  * Inner refits past the third do nothing. Layers 1-7 at 100M exhausted all 8 rounds and
#    oscillated back to where they started -- the concept direction rotates with depth, so
#    re-removing it at one layer does not converge. --max-inner 3 keeps the part that works.
#
#  * Select on CE, then on forget. Among depths that are still language models, take the deepest:
#    at 100M that rule picks depth 3, which is also the knee of the trade-off and the depth
#    lp_distill had been using all along.
#
#  * Stage 2 uses the joint retain objective (--retain-mode sum) and adds splice LAST, which is
#    what run_ladder_sum.sh does at 100M. Steps stay flat at 1500: under sum every step updates
#    every task, so scaling by k would give the k=5 rung five times the k=1 rung's training.
#
# 500M is 14 blocks x 1536, so --layers is 1-14 for stage 2 (the scripts default to 1-12, which
# would silently leave the top two blocks untrained) and block 14 cannot be folded (final RMSNorm).
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
# Fragmentation matters here: the first 500M attempt died asking for 40 MiB with
# 23 MiB free and 647 MiB reserved-but-unallocated.
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
PREFIX=${PREFIX:-runs/m5_fd}
FOLD_LAYERS=${FOLD_LAYERS:-0-5}
UNIFORM=8.3178                     # ln(4096), the vocab is 4096 for both model sizes

for f in features/GenomeOcean-500M results/probe_GenomeOcean-500M.csv \
         features/GenomeOcean-500M_randinit_s0 results/probe_GenomeOcean-500M_randinit_s0.csv; do
  [ -e "$f" ] || { echo "MISSING $f -- run prep_500m.sh first"; exit 1; }
done

# ---- stage 1: shallow fold-depth sweep, checkpoint every layer ------------------------------
if ! ls -d ${PREFIX}_s0L*/ >/dev/null 2>&1; then
  echo "[m5] stage-1 fold $FOLD_LAYERS, checkpoint every round  $(date +%H:%M:%S)"
  $PY leace_progressive.py --model 500M --forget phage_fragments \
      --layers "$FOLD_LAYERS" --max-inner 3 \
      --round-out "$PREFIX" --out "${PREFIX}_final/model" \
      > logs/m5_stage1.log 2>&1
fi
echo "[m5] stage-1 checkpoints: $(ls -d ${PREFIX}_s0L*/ 2>/dev/null | wc -l)"

# ---- screen each depth with a k=1 repair, then pick on CE -----------------------------------
for d in ${PREFIX}_s0L*/; do
  L=$(basename "$d"); L=${L##*L}
  name="m5_dsw_L${L}"
  [ -d "runs/$name/model" ] && { echo "[m5] $name exists"; continue; }
  echo "[m5] === screen depth $L  $(date +%H:%M:%S)"
  $PY unlearn_randlabel.py --model 500M \
      --init-checkpoint "runs/$(basename ${PREFIX})_s0L${L}/model" \
      --forget phage_fragments --retain emp_H3 \
      --forget-target randinit --retain-anchor self --retain-mode sum \
      --layers 1-14 --max-steps 1500 --forget-epochs 1 --grad-checkpoint \
      --lr 3e-5 --batch-size 8 --eval-every 500 \
      --run-name "$name" > "logs/${name}.log" 2>&1
  # NO eval here. The selection rule is "deepest fold still beating uniform CE", and CE comes
  # from this run's own eval line -- scoring the depths we are about to discard cost 4.6 hours
  # and decided nothing. The chosen depth gets a full evalall as part of the ladder.
done

# Deepest depth whose model still beats uniform CE. CE comes free from each run's final eval
# line; no extra GPU. A depth that fails this is not a candidate however well its probe scores.
BEST=""
for d in $(ls -d ${PREFIX}_s0L*/ | sed 's/.*L//; s|/||' | sort -n); do
  ce=$(grep -oE 'eval step 1500: phage_fragments=[0-9.]+' "logs/m5_dsw_L${d}.log" 2>/dev/null \
       | tail -1 | grep -oE '[0-9.]+$')
  [ -z "$ce" ] && continue
  keep=$(awk -v a="$ce" -v b="$UNIFORM" 'BEGIN{print (a<b)?1:0}')
  echo "[m5] depth $d: phage CE $ce  $([ "$keep" = 1 ] && echo 'usable' || echo 'ABOVE UNIFORM - not a language model')"
  # STOP at the first failure rather than keeping the deepest usable anywhere in the range:
  # CE is not guaranteed monotone in depth, and a depth that dips back under uniform AFTER a
  # collapse is the GRIN artifact this rule exists to exclude, not a recovered model.
  [ "$keep" = 1 ] || break
  BEST="$d"
done
[ -z "$BEST" ] && { echo "[m5] no depth stays below uniform CE; stopping before the ladder."; exit 2; }
echo "[m5] chosen stage-1 depth: $BEST"
STAGE1="runs/$(basename ${PREFIX})_s0L${BEST}/model"

# ---- stage 2: the sum-mode ladder, splice last ----------------------------------------------
rung () {
  local name=$1; shift
  [ -d "runs/$name/model" ] && { echo "[m5] $name exists"; return; }
  echo "[m5] === $name  k=$#  retain='$*'  $(date +%H:%M:%S)"
  $PY unlearn_randlabel.py --model 500M \
      --init-checkpoint "$STAGE1" \
      --forget phage_fragments --retain "$@" \
      --forget-target randinit --retain-anchor self --retain-mode sum \
      --layers 1-14 --max-steps 1500 --forget-epochs 1 --grad-checkpoint \
      --lr 3e-5 --batch-size 8 --eval-every 500 \
      --run-name "$name" > "logs/${name}.log" 2>&1
  echo "[m5] $name trained $(date +%H:%M:%S); scoring"
  FORGET=phage_fragments ./evalall.sh "$name" "500M sum-mode ladder, splice last"
}
rung m5_sum1 emp_H3
rung m5_sum2 emp_H3 prom_300_all
rung m5_sum3 emp_H3 prom_300_all prom_300_tata
rung m5_sum4 emp_H3 prom_300_all prom_300_tata nt_H3K9me3
rung m5_sum5 emp_H3 prom_300_all prom_300_tata nt_H3K9me3 splice_reconstructed

echo "[m5] done $(date +%H:%M:%S)"
$PY frontier_all.py --show --base GenomeOcean-500M --randinit GenomeOcean-500M_randinit_s0
