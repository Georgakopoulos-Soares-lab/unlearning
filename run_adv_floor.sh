#!/bin/bash
# run_adv_floor.sh -- adversarial Fisher, hinged at the RANDOM-INIT FLOOR, from rel_ho.
#
# THREE CHANGES FROM rel_ho_adv, each forced by a number in its own log.
#
# 1. STOP AT THE FLOOR, NOT AT ZERO. The benchmark scores forgetting against an untrained
#    network. Measured Fisher on phage, layers 1-12: base mean 10.48, random init mean 0.40
#    (1.28 at L1 falling to 0.17 at L12), rel_ho 0.43 -- i.e. rel_ho is ALREADY at the floor.
#    rel_ho_adv's unhinged term drove the batch read to -0.11, past the floor into
#    anti-separability, spending capacity on something the scorecard does not reward. Each term
#    is now (J - J_floor)+ / (J_base - J_floor): the scorecard's retention formula in Fisher
#    space, 0 = floor, 1 = untouched, and no gradient at all once a direction is at the floor.
#
# 2. THE L2 RETAIN ANCHOR GOES TO 0.1. In rel_ho_adv the population forget Fisher went
#    0.238 -> 4.839 in the first 150 steps while pull_retain fell 1.354 -> 0.418. The anchor
#    pulls retain features back to BASE geometry, and moving toward base restores phage -- the
#    same mechanism as the relearn attack's control arm (no phage in the data, 84% restored) and
#    as undo_a100 (3% -> 92% purely from being trained to model DNA well). The Fisher hinge on
#    retain read 0.00-0.28 throughout, so retain separability was never the thing at risk; the
#    L2 term was doing damage that --alpha-retain-fisher exists to make unnecessary.
#
# 3. A SET OF DIRECTIONS, REFIT EVERY 10 STEPS. At refit @601 the population Fisher along the
#    fresh direction was 3.726; 24 steps later the batch read was -0.055, and the next refit
#    found 3.7 again along a new direction. Nulling one direction is one linear constraint per
#    layer and the model does it almost at once. Directions are now refit from the step batches'
#    own features -- free, no extra forwards -- and the last 8 are penalised together, so a
#    direction already paid for cannot be reused. The 150-step large-n refit stays, as the
#    honest instrument and to put a well-powered direction in the bank.
#
# WHAT WOULD COUNT. Population forget Fisher stays near 0.40 (the floor) instead of rebounding,
# retain holds, and the relearn arms stay flat. rel_ho already reaches the floor; the question
# is whether holding it under a current adversary WRITES it into the weights.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
RUN=${RUN:-rel_ho_floor}
MODEL=${MODEL:-100M}
FR=FRONTIER_REGEDIT_${MODEL}.tsv
STEPS=${STEPS:-1500}

if [ ! -d "runs/$RUN/model" ]; then
  $PY unlearn_advprobe.py --model "$MODEL" --init-checkpoint runs/rel_ho/model \
      --forget phage_fragments --retain emp_H3 --layers 1-12 \
      --steps "$STEPS" --lr 1e-5 \
      --adv-n 20000 --adv-refit-every 150 \
      --floor-tag GenomeOcean-100M_randinit_s0 --level-n 8000 \
      --w-refit 10 --w-keep 8 --w-buffer 4096 \
      --alpha-forget 1.0 --alpha-retain 0.1 --alpha-retain-fisher 1.0 \
      --forget-batch-size 32 --retain-batch-size 32 \
      --eval-every 500 --run-name "$RUN" > "logs/${RUN}.log" 2>&1
  rc=$?
  echo "[floor] train rc=$rc $(date '+%m-%d %H:%M')"
  [ $rc -eq 0 ] || { tail -15 "logs/${RUN}.log"; exit 1; }
fi
echo "--- population forget Fisher (floor = 0.40, base = 10.48) ---"
grep "refit @" "logs/${RUN}.log"
grep -E "eval step" "logs/${RUN}.log" | tail -3

MODEL=$MODEL FRONTIER=$FR ./evalall.sh "$RUN" \
    "adversarial Fisher hinged at the random-init floor, 8 rolling directions, retain L2 0.1" \
    > "logs/${RUN}_eval.log" 2>&1
echo "[floor] scored rc=$?"
grep "^$RUN" "results/$FR" | tail -1 | cut -c1-200

CKPT="runs/$RUN/model" TAG="$RUN" ./run_relearn.sh > "logs/relearn_${RUN}_driver.log" 2>&1
$PY relearn_compare.py --tags "$RUN" rel_ho lp_distill --scratch-tag baseline \
    --out "results/RELEARN_COMPARE_${RUN}.md" 2>&1 | tail -20
echo "[floor] DONE $(date '+%m-%d %H:%M')"
