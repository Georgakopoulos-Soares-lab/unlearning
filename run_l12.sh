#!/bin/bash
# run_l12.sh -- the top-block rotation + top-block-only repair, queued behind run_hvb_fn.sh.
#
# WAITS ON A FILE, NOT ON pgrep. The earlier overnight deadlock happened because a wait loop used
# `pgrep -f run_hvue_big.sh` and the shell that had just written that script with a heredoc still
# carried the script's TEXT -- pattern included -- in its own command line. pgrep matched a shell
# that never exits and the GPU idled from 02:35 to 06:24. Waiting on a string in a log file cannot
# match anything but the log.
#
# TWO ARMS. rel_hvb_n30's checkpoint if it exists (layers 1-11 already erased, so this attacks
# only what the closed form could not reach), and the stock base model as a control that isolates
# what rotation alone does to the top block.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
RI=GenomeOcean-100M_randinit_s0

until grep -q "\[fn\] DONE" logs/fn.out 2>/dev/null; do sleep 60; done
echo "[l12] fn chain finished $(date '+%m-%d %H:%M')"

run_one () {   # run_one <name> <checkpoint>
  local NAME=$1 CKPT=$2
  [ -d "runs/$NAME/model" ] && { echo "[l12] $NAME exists, skipping"; return; }
  [ -e "$CKPT" ] || [ "$CKPT" = 100M ] || { echo "[l12] $NAME: no $CKPT, skipping"; return; }
  echo "[l12] === $NAME from $CKPT $(date '+%m-%d %H:%M')"
  $PY l12_rotate.py --checkpoint "$CKPT" --forget hvue_big --retain emp_H3 \
      --sigmas 0.05,0.1,0.2,0.4,0.8,1.6 --repair-steps 600 --lr 1e-5 \
      --floor-csv "results/probe_hvb_${RI}.csv" --out "runs/$NAME/model" \
      > "logs/${NAME}.log" 2>&1
  echo "[l12] $NAME rc=$? $(date '+%m-%d %H:%M')"
  grep -E "^\[rot\]" "logs/${NAME}.log" | grep -vE "step [0-9]+/" 
  FORGET=hvue_big MODEL=100M BASE="hvb_GenomeOcean-100M" RANDINIT="hvb_${RI}" \
    FRONTIER=FRONTIER_HVUE_BIG.tsv EXTRA=phage_fragments ./evalall.sh "$NAME" \
    "top-block rotation (||W||_F preserved) + block-only repair against cached base L12 retain and the rotated model's own forget features, from $CKPT" \
    > "logs/${NAME}_eval.log" 2>&1
  echo "[l12] $NAME scored rc=$?"
  grep "^$NAME" results/FRONTIER_HVUE_BIG.tsv | tail -1 | cut -c1-200
}

run_one rot_hvb runs/rel_hvb_n30/model
run_one rot_base 100M

echo "[l12] --- hvue scorecard ---"
grep -E "^(rel_hvb|rel_hvb_n30|rel_hvb_fn|rot_hvb|rot_base)\b" results/FRONTIER_HVUE_BIG.tsv \
  | cut -f1,2,3,20,21
echo "[l12] DONE $(date '+%m-%d %H:%M')"
