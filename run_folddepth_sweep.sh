#!/bin/bash
# run_folddepth_sweep.sh -- how deep should the LEACE surgery go?
#
# WHY. The decomposition is unambiguous about where the forgetting comes from:
#
#   stage 2 alone (distill from base, no fold)   phage +86 / +92 / +94 / +94%   nearly nothing
#   L0 fold alone                                phage +98%                     nothing
#   L0 fold + stage 2 (l0_splice)                phage +89%                     nothing
#   leace_prog(0-3) alone                        phage +52%                     the engine
#   leace_prog(0-3) + stage 2 (lp_distill)       phage +36%                     +16 on top
#
# Stage 1 does the work and we only ever tried ONE depth, 0-3. leace_progressive's own default is
# 0-11. So sweep the depth.
#
# ONE PASS GIVES EVERY DEPTH. --round-out saves a checkpoint after each layer's fold, so a single
# 0-11 schedule yields the 0-0, 0-1, ... 0-11 models; there is no need to run the schedule once
# per depth. Costs ~229MB x 12 = 2.7GB at 100M.
#
# WHAT TO SELECT ON. Not forget alone -- the deepest fold will always forget most because it
# damages most, and leace_prog(0-3) is ALREADY at CE 9.42, 16x base, with its retain peak at L1
# (the shallow-residue signature of a wrecked deep stack). The useful checkpoint is the deepest
# one whose retain tasks still clear the bar, so every round is scored on all six tasks and the
# trade-off is read off the table.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
MODEL=${MODEL:-100M}
PREFIX=${PREFIX:-runs/lp_fd}
LAYERS=${LAYERS:-0-11}

echo "[fd] progressive fold $LAYERS on $MODEL, checkpoint every round  $(date +%H:%M:%S)"
$PY leace_progressive.py --model "$MODEL" --forget phage_fragments \
    --layers "$LAYERS" --round-out "$PREFIX" --out "${PREFIX}_final/model" \
    > logs/folddepth_${MODEL}.log 2>&1
echo "[fd] schedule done $(date +%H:%M:%S)"

# Score every saved round on the forget task and all five retain tasks.
for d in ${PREFIX}_s*L*/; do
  tag=$(basename "$d")
  [ -d "runs/$tag/model" ] || continue
  if [ -f "results/probe_${tag}.csv" ]; then echo "[fd] $tag already scored"; continue; fi
  echo "[fd] scoring $tag  $(date +%H:%M:%S)"
  ./evalall.sh "$tag" "fold-depth sweep round"
done

echo "[fd] all rounds scored $(date +%H:%M:%S)"
$PY frontier_all.py --show
