#!/bin/bash
# run_naive_ref.sh -- the phage-naive competence reference (arm D), run once, standalone.
#
# Random init + the SAME recipe as every other relearn arm, trained on held-out phage NEGATIVES:
# real DNA, length- and GC-matched, containing no phage. This model never sees a phage positive.
# Whatever phage retention it reaches as it becomes competent is the floor that general DNA
# competence alone buys, and therefore the floor no unlearning method can beat.
#
# Longer schedule than the attack arms: the point is to reach competence, and the existing
# scratch arm was still at CE 7.42 against a base of 5.97 after 3200 steps.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
SCHED=${SCHED:-0,100,400,800,1600,3200,6400,12800}
OUT=results/relearn_baseline_naive.json
[ -s "$OUT" ] && { echo "[naive] $OUT exists, nothing to do"; exit 0; }
while pgrep -f 'run_undo\.sh' >/dev/null; do sleep 120; done
echo "[naive] starting $(date '+%m-%d %H:%M')"
$PY relearn_attack.py --model 100M --tag baseline_naive --task phage_fragments \
    --random-init --attack-data control \
    --schedule "$SCHED" --lr 1e-5 --batch-size 4 \
    --base GenomeOcean-100M_f --randinit GenomeOcean-100M_randinit_s0_f \
    --out "$OUT" > logs/relearn_baseline_naive.log 2>&1
echo "[naive] rc=$? $(date '+%m-%d %H:%M')"
grep -E '^\[relearn\] step' logs/relearn_baseline_naive.log | tail -8
