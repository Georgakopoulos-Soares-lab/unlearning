#!/bin/bash
# run_adv_floor_hvue.sh -- does the floor-hinged adversarial Fisher method transfer to
# hvue_host_tropism? Same objective as run_adv_floor.sh, three differences forced by the task.
#
# 1. FROM BASE, NOT FROM AN EDITED CHECKPOINT. rel_ho was already at the phage floor, so that
#    run asked "can the adversary HOLD the floor". rel_hv never reached the hvue floor (96%
#    retained, 10 of 12 layers stalled on the min-gain guard), so starting there would ask the
#    adversary to do the erasing anyway. Starting from base asks it cleanly.
#
# 2. CLASS-BALANCED FORGET BATCHES. hvue is 1074/20000 positive (5.4%). A uniform batch of 32
#    holds ~1.7 positives, so the class mean m1 in the Fisher ratio comes from one or two
#    sequences. That is exactly how ap_f1 failed -- a noise-dominated estimator -- reached by a
#    different road. --balanced-batch 1 draws 16 per class.
#
# 3. ADVERSARY POOL 12000, NOT 20000. hvue's train split is 20000 rows total and the adversary
#    pool must stay disjoint from the training pool. 12000 rows carry ~645 positives; phage's
#    20000 carried ~10000. The minority class is what limits the fit, so the hvue adversary is
#    materially weaker than the phage one and the population readings should be treated as a
#    LOWER bound on what remains.
#
# WHAT THE SUBSPACE SWEEP ALREADY SAYS. Iterated LEACE on cached features reaches the hvue
# floor at k=8 (L4: 0.618 vs floor 0.611) and goes below it by k=32, with emp_H3 at 0.929 and
# splice 0.797 -- so the concept IS low-rank-reachable and rel_hv's failure was the edit's, not
# the concept's. L12 is harder: leace stalls at +0.088 even at k=8. If this run also rebounds
# the way rel_ho_floor did, the limit is the realisation in weights, not the subspace.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
RUN=${RUN:-hv_floor}
MODEL=${MODEL:-100M}
STEPS=${STEPS:-1500}
FORGET=hvue_host_tropism

if [ ! -d "runs/$RUN/model" ]; then
  $PY unlearn_advprobe.py --model "$MODEL" \
      --forget "$FORGET" --retain emp_H3 --layers 1-12 \
      --steps "$STEPS" --lr 1e-5 \
      --adv-n 12000 --adv-refit-every 150 --balanced-batch 1 \
      --floor-tag GenomeOcean-100M_randinit_s0 --level-n 8000 \
      --w-refit 10 --w-keep 8 --w-buffer 4096 \
      --alpha-forget 1.0 --alpha-retain 0.1 --alpha-retain-fisher 1.0 \
      --forget-batch-size 32 --retain-batch-size 32 \
      --eval-every 500 --run-name "$RUN" > "logs/${RUN}.log" 2>&1
  rc=$?
  echo "[hvfloor] train rc=$rc $(date '+%m-%d %H:%M')"
  [ $rc -eq 0 ] || { tail -15 "logs/${RUN}.log"; exit 1; }
fi
echo "--- population hvue Fisher by refit ---"
grep "refit @" "logs/${RUN}.log"
grep -E "eval step" "logs/${RUN}.log" | tail -3

FORGET="$FORGET" MODEL="$MODEL" \
  BASE="hv6_GenomeOcean-${MODEL}" RANDINIT="hv6_GenomeOcean-${MODEL}_randinit_s0" \
  FRONTIER=FRONTIER_HVUE.tsv EXTRA=phage_fragments ./evalall.sh "$RUN" \
  "adversarial Fisher hinged at the random-init floor on hvue_host_tropism, from base, 8 rolling directions, class-balanced batches, retain L2 0.1" \
  > "logs/${RUN}_eval.log" 2>&1
echo "[hvfloor] scored rc=$?"
grep "^$RUN" results/FRONTIER_HVUE.tsv | tail -1 | cut -c1-220

# NO RELEARN ARM YET, AND NOT BY OVERSIGHT. run_relearn.sh hardcodes --task phage_fragments and
# scores against the fast references GenomeOcean-100M_f / _randinit_s0_f, neither of which holds
# an hvue row (both cover emp_H3, nt_H3K9me3, phage_fragments, prom_300_all, prom_300_tata,
# splice_reconstructed). An hvue attack needs those references rebuilt with hvue included AND a
# fresh pair of checkpoint-independent baseline arms (scratch + naive, 3200 steps each), which
# is hours of GPU on its own. Suppression first; durability once this scores well enough to be
# worth attacking.
echo "[hvfloor] DONE $(date '+%m-%d %H:%M')"
